"""Tests for bob_harness.runs (in-process RunRegistry + run.json snapshots)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

import bob_harness.runs
from bob_harness.runs import RunRegistry, read_run_snapshot

SID = "AAAAAAAA"
_MILESTONE = "[status] pipeline coding: phase 2/5 build started"
_TICK = "[status] build: running 1m30s"


async def _sleeper(ev: asyncio.Event) -> None:
    await ev.wait()


Spawn = Callable[[], "asyncio.Task[None]"]


@pytest.fixture
async def spawn() -> AsyncIterator[Spawn]:
    """Create sleeper tasks; cancel and gather all of them at teardown."""
    tasks: list[asyncio.Task[None]] = []

    def _spawn() -> asyncio.Task[None]:
        task = asyncio.create_task(_sleeper(asyncio.Event()))
        tasks.append(task)
        return task

    yield _spawn
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


def _session_dir(root: Path, sid: str = SID) -> Path:
    directory = root / sid
    directory.mkdir()
    return directory


async def test_register_snapshot_and_run_json(tmp_path: Path, spawn: Spawn) -> None:
    directory = _session_dir(tmp_path)
    reg = RunRegistry(tmp_path, clock=lambda: 1000.0)
    task = spawn()
    reg.register(SID, task, agent="opencode", pipeline="coding", surface="web")
    snap = reg.snapshot(SID)
    assert snap == {
        "agent": "opencode",
        "pipeline": "coding",
        "surface": "web",
        "started_at": "1970-01-01T00:16:40Z",
        "elapsed_s": 0,
        "last_status": None,
        "queued": 0,
        "owned": True,
    }
    assert reg.active(SID) is True
    on_disk = read_run_snapshot(directory, clock=lambda: 1000.0)
    assert on_disk is not None and on_disk["agent"] == "opencode"


async def test_note_status_milestone_writes_run_json_tick_only_memory(
    tmp_path: Path, spawn: Spawn
) -> None:
    directory = _session_dir(tmp_path)
    t = [1000.0]
    reg = RunRegistry(tmp_path, clock=lambda: t[0])
    task = spawn()
    reg.register(SID, task, agent="hermes", pipeline=None, surface="discord")
    t[0] = 1090.0
    reg.note_status(SID, _MILESTONE)
    snap = reg.snapshot(SID)
    assert snap is not None
    assert snap["last_status"] == _MILESTONE and snap["elapsed_s"] == 90
    assert "last_activity_s" not in snap
    assert read_run_snapshot(directory, clock=lambda: 1090.0)["last_status"] == _MILESTONE

    reg.note_status(SID, _TICK)
    assert reg.snapshot(SID)["last_status"] == _TICK  # memory updated
    on_disk = read_run_snapshot(directory, clock=lambda: 1200.0)
    assert on_disk["last_status"] == _MILESTONE  # tick never rewrites run.json
    assert on_disk["elapsed_s"] == 200  # recomputed from started_at


async def test_note_status_unknown_session_is_noop(tmp_path: Path) -> None:
    reg = RunRegistry(tmp_path)
    reg.note_status(SID, _MILESTONE)
    assert reg.snapshot(SID) is None
    assert not (tmp_path / SID).exists()


async def test_queue_take_and_finish_clears(tmp_path: Path, spawn: Spawn) -> None:
    directory = _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    task = spawn()
    reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
    assert reg.enqueue(SID, "also add tests") == 1
    assert reg.enqueue(SID, "and docs") == 2
    assert reg.snapshot(SID)["queued"] == 2
    assert reg.take_queue(SID) == ["also add tests", "and docs"]
    assert reg.take_queue(SID) == []
    assert reg.active(SID) is True
    reg.finish(SID, task)
    assert reg.active(SID) is False
    assert reg.snapshot(SID) is None
    assert read_run_snapshot(directory) is None
    assert not (directory / "run.json").exists()


async def test_finish_is_identity_checked(tmp_path: Path, spawn: Spawn) -> None:
    _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    old = spawn()
    new = spawn()
    reg.register(SID, new, agent="hermes", pipeline=None, surface="web")
    assert reg.finish(SID, old) is None  # stale owner: no-op
    assert reg.active(SID) is True
    reg.finish(SID, None)  # entry has a task, None does not match
    assert reg.active(SID) is True
    reg.enqueue(SID, "x")
    assert reg.finish(SID, new) == ["x"]  # leftover queue returned
    assert reg.active(SID) is False


async def test_placeholder_attach_and_finish_none(tmp_path: Path, spawn: Spawn) -> None:
    directory = _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    reg.register_pending(SID, surface="discord")
    assert reg.active(SID) is True
    assert reg.snapshot(SID)["agent"] is None
    assert (directory / "run.json").is_file()
    reg.finish(SID, None)  # placeholder (no task) matches None
    assert reg.active(SID) is False
    assert not (directory / "run.json").exists()

    reg.register_pending(SID, surface="web")
    task = spawn()
    reg.attach(SID, task, agent="opencode", pipeline="coding")
    snap = reg.snapshot(SID)
    assert snap["agent"] == "opencode" and snap["pipeline"] == "coding"
    assert snap["surface"] == "web"
    assert read_run_snapshot(directory)["agent"] == "opencode"
    reg.finish(SID, None)  # entry now owned by task
    assert reg.active(SID) is True
    reg.finish(SID, task)
    assert reg.active(SID) is False


async def test_continue_keeps_entry_as_continuation(tmp_path: Path, spawn: Spawn) -> None:
    _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    task = spawn()
    reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
    reg.mark_settling(SID)
    reg.continue_(SID)
    assert reg.active(SID) is True
    assert reg.cancel_reason(SID) is None
    # Continuation has no task: finish(None) matches it, old task does not.
    reg.finish(SID, task)
    assert reg.active(SID) is True
    # And it is not settling any more: cancel acts like a placeholder cancel.
    assert await reg.cancel(SID, reason="stopped by user") == []
    reg.finish(SID, None)
    assert reg.active(SID) is False


async def test_enqueue_without_run_returns_none(tmp_path: Path) -> None:
    reg = RunRegistry(tmp_path)
    assert reg.enqueue(SID, "x") is None
    assert reg.take_queue(SID) == []
    assert reg.active(SID) is False


async def test_cancel_cancels_task_waits_and_drops_queue(tmp_path: Path) -> None:
    _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    reaped: list[str] = []

    async def _run() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0)  # cooperative cleanup takes a loop turn
            reaped.append("reaped")

    task = asyncio.create_task(_run())
    await asyncio.sleep(0)
    reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
    reg.enqueue(SID, "later")
    dropped = await reg.cancel(SID, reason="stopped by user")
    assert dropped == ["later"]
    assert task.cancelled() and reaped == ["reaped"]
    assert reg.cancel_reason(SID) == "stopped by user"
    assert reg.snapshot(SID)["queued"] == 0
    assert reg.active(SID) is True  # entry stays until finish


async def test_cancel_from_inside_own_task_returns_dropped(tmp_path: Path) -> None:
    _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    result: dict[str, object] = {}

    async def _run() -> None:
        await asyncio.sleep(0)  # let the test register + enqueue first
        result["dropped"] = await reg.cancel(SID, reason="stopped by user")
        await asyncio.sleep(1)  # the pending cancellation lands here

    task = asyncio.create_task(_run())
    reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
    reg.enqueue(SID, "q")
    await asyncio.wait({task}, timeout=2)
    assert result["dropped"] == ["q"]
    assert task.cancelled()


async def test_cancel_times_out_on_slow_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _session_dir(tmp_path)
    monkeypatch.setattr(bob_harness.runs, "CANCEL_TIMEOUT_S", 0.01)
    reg = RunRegistry(tmp_path)
    release = asyncio.Event()

    async def _run() -> None:
        try:
            await asyncio.Event().wait()
        finally:
            await asyncio.shield(release.wait())  # cleanup outlives the timeout

    task = asyncio.create_task(_run())
    await asyncio.sleep(0)
    reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
    assert await reg.cancel(SID, reason="stopped by user") == []
    assert not task.done()
    release.set()
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()


async def test_register_warns_when_replacing_live_task(
    tmp_path: Path, spawn: Spawn, caplog: pytest.LogCaptureFixture
) -> None:
    _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    with caplog.at_level("WARNING", logger="bob_harness.runs"):
        reg.register_pending(SID, surface="web")
        reg.register(SID, spawn(), agent="hermes", pipeline=None, surface="web")
        assert "replac" not in caplog.text  # placeholder: silent
        reg.register(SID, spawn(), agent="hermes", pipeline=None, surface="web")
    assert "replac" in caplog.text and SID in caplog.text


async def test_cancel_settling_returns_finishing(tmp_path: Path, spawn: Spawn) -> None:
    _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    task = spawn()
    reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
    reg.enqueue(SID, "keep me")
    reg.mark_settling(SID)
    assert await reg.cancel(SID, reason="stopped by user") == "finishing"
    await asyncio.sleep(0)
    assert not task.done()
    assert reg.cancel_reason(SID) is None
    assert reg.take_queue(SID) == ["keep me"]


async def test_cancel_placeholder_sets_reason_without_awaiting(tmp_path: Path) -> None:
    _session_dir(tmp_path)
    reg = RunRegistry(tmp_path)
    reg.register_pending(SID, surface="web")
    reg.enqueue(SID, "a")
    assert await reg.cancel(SID, reason="stopped by user") == ["a"]
    assert reg.cancel_reason(SID) == "stopped by user"
    assert reg.take_queue(SID) == []


async def test_cancel_unknown_returns_none(tmp_path: Path) -> None:
    assert await RunRegistry(tmp_path).cancel(SID, reason="x") is None


async def test_register_without_session_dir_does_not_create_it(
    tmp_path: Path, spawn: Spawn
) -> None:
    reg = RunRegistry(tmp_path)
    task = spawn()
    reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
    assert reg.active(SID) is True
    assert not (tmp_path / SID).exists()


async def test_run_json_write_errors_are_logged_not_raised(
    tmp_path: Path, spawn: Spawn, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _session_dir(tmp_path)

    def _boom(path: object, obj: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("bob_harness.runs.write_json_atomic", _boom)
    reg = RunRegistry(tmp_path)
    task = spawn()
    with caplog.at_level("WARNING", logger="bob_harness.runs"):
        reg.register(SID, task, agent="hermes", pipeline=None, surface="web")
        reg.note_status(SID, _MILESTONE)
    assert reg.active(SID) is True
    assert "disk full" in caplog.text


def test_read_run_snapshot_missing_or_corrupt_returns_none(tmp_path: Path) -> None:
    directory = _session_dir(tmp_path)
    assert read_run_snapshot(directory) is None
    (directory / "run.json").write_text("{torn", encoding="utf-8")
    assert read_run_snapshot(directory) is None
    (directory / "run.json").write_text("[1, 2]", encoding="utf-8")
    assert read_run_snapshot(directory) is None
    assert read_run_snapshot(tmp_path / "missing") is None


def test_clear_stale_removes_run_json(tmp_path: Path) -> None:
    d = _session_dir(tmp_path)
    other = _session_dir(tmp_path, "BBBBBBBB")
    (d / "run.json").write_text(json.dumps({"agent": "x"}))
    (other / "meta.json").write_text("{}")
    RunRegistry(tmp_path).clear_stale()
    assert not (d / "run.json").exists()
    assert (other / "meta.json").exists()


def test_clear_stale_missing_root_is_noop(tmp_path: Path) -> None:
    RunRegistry(tmp_path / "nope").clear_stale()
    assert not (tmp_path / "nope").exists()


def test_manager_exposes_runs(cfg) -> None:
    from bob_harness.session_manager import SessionManager

    manager = SessionManager(cfg)
    assert isinstance(manager.runs, RunRegistry)
    assert manager.runs.sessions_root == manager.sessions_root


async def test_cancel_stale_placeholder_drops_entry(tmp_path: Path) -> None:
    """Backstop: a task-less entry older than STALE_PENDING_S (its turn starter
    vanished) is dropped by cancel() instead of lingering forever."""
    from bob_harness.runs import STALE_PENDING_S

    _session_dir(tmp_path)
    now = [1000.0]
    reg = RunRegistry(tmp_path, clock=lambda: now[0])
    reg.register_pending(SID, surface="web")
    reg.enqueue(SID, "a")
    now[0] += STALE_PENDING_S + 1
    assert await reg.cancel(SID, reason="stopped by user") == ["a"]
    assert not reg.active(SID)
    assert not (tmp_path / SID / "run.json").exists()


async def test_cancel_fresh_placeholder_keeps_entry(tmp_path: Path) -> None:
    _session_dir(tmp_path)
    now = [1000.0]
    reg = RunRegistry(tmp_path, clock=lambda: now[0])
    reg.register_pending(SID, surface="web")
    now[0] += 60
    assert await reg.cancel(SID, reason="stopped by user") == []
    assert reg.active(SID) and reg.cancel_reason(SID) == "stopped by user"
