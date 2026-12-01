"""Stall watchdog around adapter streams (task test-long-running-tasks, Task 5)."""

from __future__ import annotations

import asyncio
import time

from bob_harness.adapters.base import RunSpec, StreamEvent
from bob_harness.pipelines.watchdog import Tick, mtime_probe, supervise_stream


async def _gen(events, delay=0.0, hang=False, closed=None):
    try:
        for e in events:
            await asyncio.sleep(delay)
            yield e
        if hang:
            await asyncio.sleep(3600)
    finally:
        if closed is not None:
            closed.append(True)


async def test_passes_events_through_and_ends():
    evs = [StreamEvent(kind="chunk", text="a"), StreamEvent(kind="final", final_text="a")]
    out = [x async for x in supervise_stream(_gen(evs), stall_timeout_s=5, tick_s=1)]
    assert out == evs


async def test_ticks_while_idle_then_stall_fails_and_closes_stream():
    closed: list = []
    out = [
        x
        async for x in supervise_stream(
            _gen([StreamEvent(kind="chunk", text="a")], hang=True, closed=closed),
            stall_timeout_s=0.4,
            tick_s=0.1,
        )
    ]
    assert any(isinstance(x, Tick) for x in out)
    assert out[-1].kind == "failed" and out[-1].error.startswith("stalled: no agent activity")
    assert closed == [True]


async def test_stall_cancels_stream_once_with_stall_reason():
    seen: list = []

    async def gen():
        try:
            await asyncio.sleep(3600)
            yield StreamEvent(kind="chunk", text="never")
        except asyncio.CancelledError as exc:
            seen.append(exc.args)
            # reap still running after the cancel: must NOT be interrupted
            await asyncio.sleep(0.3)
            seen.append("reaped")
            raise

    out = [x async for x in supervise_stream(gen(), stall_timeout_s=0.2, tick_s=0.05)]
    assert seen == [("stall",), "reaped"]
    assert out[-1].kind == "failed"


async def test_probe_activity_defers_stall(tmp_path):
    f = tmp_path / "agent.log"
    f.write_text("x")

    async def touch():
        for _ in range(6):
            await asyncio.sleep(0.1)
            f.write_text(str(time.time()))

    toucher = asyncio.create_task(touch())
    started = time.monotonic()
    out = [
        x
        async for x in supervise_stream(
            _gen([], hang=True), stall_timeout_s=0.3, tick_s=0.05, probe=mtime_probe([tmp_path])
        )
    ]
    await toucher
    assert time.monotonic() - started >= 0.6  # kept alive by the probe
    assert out[-1].kind == "failed"


def test_mtime_probe_files_dirs_and_missing(tmp_path):
    d = tmp_path / "logs"
    d.mkdir()
    (d / "a.log").write_text("x")
    db = tmp_path / "state.db"
    db.write_text("x")
    probe = mtime_probe([d, db, tmp_path / "missing"])
    first = probe()
    assert first is not None
    import os

    os.utime(d / "a.log", (first + 10, first + 10))
    assert probe() == first + 10
    assert mtime_probe([tmp_path / "nope"])() is None


async def test_stall_kills_real_opencode_child(tmp_path):
    from bob_harness.adapters.opencode import OpencodeAdapter
    from bob_harness.config import OpencodeAgentsConfig
    from bob_harness.persist import read_jsonl

    ad = OpencodeAdapter(
        OpencodeAgentsConfig(workdir_root=str(tmp_path / "p")), persist_dir=tmp_path
    )
    ad._build_argv = lambda spec, wd: ["/bin/sleep", "30"]  # type: ignore[method-assign]
    t0 = time.monotonic()
    out = [
        x
        async for x in supervise_stream(
            ad.run(RunSpec(prompt="x", workdir=str(tmp_path / "p" / "w"))),
            stall_timeout_s=1,
            tick_s=0.2,
        )
    ]
    assert time.monotonic() - t0 < 10
    assert out[-1].kind == "failed"
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["exit_code"] in (-15, -9)
    assert row["error"] == "cancelled by harness: stall"


async def test_stall_escalates_to_sigkill_without_second_cancel(tmp_path):
    """A child ignoring SIGTERM must still be SIGKILLed: the watchdog cancels
    once and then waits for the adapter's full SIGTERM -> SIGKILL reap."""
    from bob_harness.adapters.opencode import OpencodeAdapter
    from bob_harness.config import OpencodeAgentsConfig
    from bob_harness.persist import read_jsonl

    ad = OpencodeAdapter(
        OpencodeAgentsConfig(workdir_root=str(tmp_path / "p")), persist_dir=tmp_path
    )
    ad._build_argv = lambda spec, wd: [  # type: ignore[method-assign]
        "/bin/sh",
        "-c",
        "trap '' TERM; sleep 30",
    ]
    out = [
        x
        async for x in supervise_stream(
            ad.run(RunSpec(prompt="x", workdir=str(tmp_path / "p" / "w"))),
            stall_timeout_s=0.5,
            tick_s=0.1,
        )
    ]
    assert out[-1].kind == "failed"
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["exit_code"] == -9
    assert row["error"] == "cancelled by harness: stall"


async def test_consumer_close_mid_tick_reaps_stream():
    closed: list = []
    agen = supervise_stream(_gen([], hang=True, closed=closed), stall_timeout_s=10, tick_s=0.05)
    first = await agen.__anext__()
    assert isinstance(first, Tick)
    await agen.aclose()
    assert closed == [True]


def test_tree_probe_sees_pruned_dir_entries_without_descending(tmp_path):
    from bob_harness.pipelines.watchdog import tree_probe

    nm = tmp_path / "node_modules"
    (nm / "deep" / "deeper").mkdir(parents=True)
    probe = tree_probe(tmp_path, prune=lambda name: name == "node_modules")
    base = probe()
    import os

    deep = nm / "deep" / "deeper" / "x.js"
    deep.write_text("x")
    os.utime(deep, (base + 50, base + 50))
    assert probe() == base  # never descends into the pruned dir
    os.utime(nm, (base + 10, base + 10))  # a new package dir appeared
    assert probe() == base + 10
    (tmp_path / "src").mkdir()
    f = tmp_path / "src" / "a.js"
    f.write_text("x")
    os.utime(f, (base + 20, base + 20))
    assert probe() == base + 20
    assert tree_probe(tmp_path / "missing")() is None


def test_tree_probe_ignores_host_os_junk_and_plain_dir_mtimes(tmp_path):
    """F2: macOS Finder/Spotlight junk in a bind-mounted workdir (and the
    root / non-pruned dir mtimes it bumps) must not count as agent activity;
    real files and new packages in pruned dirs still do."""
    import os

    from bob_harness.pipelines.watchdog import tree_probe

    (tmp_path / "src").mkdir()
    (tmp_path / "node_modules").mkdir()
    old = time.time() - 1000
    for path in (tmp_path / "src", tmp_path / "node_modules", tmp_path):
        os.utime(path, (old, old))
    probe = tree_probe(tmp_path, prune=lambda name: name == "node_modules")
    base = probe()
    for name in (".DS_Store", "._foo", "Thumbs.db", "desktop.ini"):
        (tmp_path / name).write_text("x")
        (tmp_path / "src" / name).write_text("x")
    for name in (".Spotlight-V100", ".Trashes", ".fseventsd"):
        (tmp_path / name).mkdir()
    assert probe() == base  # junk + the root/src dir mtimes it bumped ignored
    (tmp_path / "src" / "app.js").write_text("x")
    after_file = probe()
    assert after_file is not None and after_file > base
    os.utime(tmp_path / "src" / "app.js", (old, old))
    assert probe() == base  # dir mtime of src (bumped) is not counted
    (tmp_path / "node_modules" / "left-pad").mkdir()  # silent npm install
    after_pkg = probe()
    assert after_pkg is not None and after_pkg > base


async def test_probe_runs_off_the_event_loop_thread():
    """Probes stat the filesystem (tree walk): initial + per-tick calls must
    run in a worker thread, never block the loop."""
    import threading

    loop_thread = threading.get_ident()
    threads: list[int] = []

    def probe():
        threads.append(threading.get_ident())

    out = [
        x
        async for x in supervise_stream(
            _gen([], hang=True), stall_timeout_s=0.3, tick_s=0.05, probe=probe
        )
    ]
    assert out[-1].kind == "failed"
    assert len(threads) >= 2  # initial + at least one tick
    assert loop_thread not in threads


async def test_probe_skipped_until_idle_reaches_tick():
    """No probe while the stream is not idle for a full tick (fake clock that
    never advances: idle stays 0), only the initial baseline probe."""
    calls: list[int] = []

    def probe():
        calls.append(1)

    stream = supervise_stream(
        _gen([], hang=True), stall_timeout_s=60, tick_s=0.02, probe=probe, clock=lambda: 0.0
    )
    ticks = 0
    async for item in stream:
        assert isinstance(item, Tick)
        ticks += 1
        if ticks == 5:
            break
    await stream.aclose()
    assert calls == [1]
