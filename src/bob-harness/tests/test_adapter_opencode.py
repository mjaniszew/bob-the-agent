"""Tests for bob_harness.adapters.opencode (argv snapshots, workdir validation,
F11 pre-seed, NDJSON parse, failures, watchdog, ledger)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import time
from pathlib import Path

import pytest

from bob_harness.adapters import get
from bob_harness.adapters.base import RunSpec, build_child_env
from bob_harness.adapters.opencode import (
    OpencodeAdapter,
    extract_session_id,
    preseed_opencode_json,
)
from bob_harness.config import OpencodeAgentsConfig, load_config
from bob_harness.persist import read_jsonl
from tests.adapters_conftest import (
    FakeProc,
    fixture_bytes,
    fixture_lines,
    install_fake_start_process,
    opencode_ndjson,
)

_BIN = "opencode"
_SEED = {
    "permission": {"edit": "allow", "bash": "allow", "webfetch": "allow"},
    "external_directory": "allow",
}


def _sub_config(tmp_path: Path, **overrides: object) -> OpencodeAgentsConfig:
    values: dict[str, object] = {
        "bin": _BIN,
        "default_model": None,
        "default_agent": "build",
        "timeout_s": 7200,
        "workdir_root": str(tmp_path / "projects"),
        "auto_approve": True,
    }
    values.update(overrides)
    return OpencodeAgentsConfig(**values)  # type: ignore[arg-type]


def _adapter(tmp_path: Path, **overrides: object) -> OpencodeAdapter:
    return OpencodeAdapter(_sub_config(tmp_path, **overrides), persist_dir=tmp_path)


def _workdir(tmp_path: Path, name: str = "demo") -> str:
    return str(tmp_path / "projects" / name)


# --- argv snapshot matrix ---------------------------------------------------


async def test_argv_snapshot_fresh_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fresh run: bin, run, <prompt-as-one-argv-element>, --format json,
    --agent (always), --dir (m3), --print-logs, --log-level WARN, --auto."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path)
    calls = install_fake_start_process(monkeypatch, FakeProc([], b"", 0))
    _ = [event async for event in adapter.run(RunSpec(prompt="echo hi", workdir=workdir))]
    argv = calls[0]["argv"]
    assert argv == [
        _BIN,
        "run",
        "echo hi",
        "--format",
        "json",
        "--agent",
        "build",
        "--dir",
        workdir,
        "--print-logs",
        "--log-level",
        "WARN",
        "--auto",
    ]
    assert calls[0]["cwd"] == workdir, "m3: cwd AND --dir both set to the workdir"
    assert json.dumps(argv).count("echo hi") == 1


async def test_argv_snapshot_session_resume_continue_matrix(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """resume_ref -> --session <id>; resume_requested (no ref) -> --continue;
    neither -> no resume flag pair at all."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "resume")
    calls = install_fake_start_process(monkeypatch, FakeProc([], b"", 0))
    _ = [
        event
        async for event in adapter.run(
            RunSpec(prompt="go", workdir=workdir, resume_ref="ses_abc123")
        )
    ]
    assert calls[0]["argv"][calls[0]["argv"].index("--session") + 1] == "ses_abc123"
    assert "--continue" not in calls[0]["argv"]

    _ = [
        event
        async for event in adapter.run(
            RunSpec(prompt="go", workdir=workdir, resume_requested=True)
        )
    ]
    assert "--continue" in calls[1]["argv"]
    assert "--session" not in calls[1]["argv"]

    _ = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert "--continue" not in calls[2]["argv"]
    assert "--session" not in calls[2]["argv"]


async def test_session_id_resume_composition(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Session-id -> resume composition across TWO adapter.run calls: run 1's
    last event carries ``sessionID: ses_compose123`` -> the final event's
    ``session_ref`` (and the ledger row) feeds run 2's ``--session`` slot."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "compose")
    from bob_harness.adapters import base as base_module

    calls: list[dict[str, object]] = []
    stream_lines = [
        b'{"type":"text","sessionID":"ses_compose123","part":{"type":"text","text":"COMPOSE_OK"}}\n',
    ]

    async def fake_start_process(argv, cwd, env):  # fresh proc per run
        calls.append({"argv": list(argv), "cwd": cwd, "env": dict(env or {})})
        return _event_stream(list(stream_lines)), True

    monkeypatch.setattr(base_module, "start_process", fake_start_process)
    run1 = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert [event.kind for event in run1] == ["started", "chunk", "final"]
    assert run1[-1].session_ref == "ses_compose123"
    row1 = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row1["session_ref"] == "ses_compose123"
    session_ref = run1[-1].session_ref
    assert session_ref is not None
    run2 = [
        event
        async for event in adapter.run(
            RunSpec(prompt="go", workdir=workdir, resume_ref=session_ref)
        )
    ]
    assert [event.kind for event in run2] == ["started", "chunk", "final"]
    argv2 = list(calls[1]["argv"])
    assert argv2[argv2.index("--session") : argv2.index("--session") + 2] == [
        "--session",
        "ses_compose123",
    ]


async def test_argv_snapshot_model_and_agent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--model from spec.model else config default (omitted when neither);
    --agent always present, spec.agent overrides the config default."""
    adapter = _adapter(tmp_path, default_model="cfg-model")
    workdir = _workdir(tmp_path, "ma")
    calls = install_fake_start_process(monkeypatch, FakeProc([], b"", 0))
    _ = [
        event
        async for event in adapter.run(
            RunSpec(prompt="go", workdir=workdir, model="spec-model", agent="plan")
        )
    ]
    argv = calls[0]["argv"]
    assert argv[argv.index("--model") + 1] == "spec-model"
    assert argv[argv.index("--agent") + 1] == "plan"
    assert argv.index("--model") < argv.index("--agent") < argv.index("--dir")

    _ = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    argv2 = calls[1]["argv"]
    assert argv2[argv2.index("--model") + 1] == "cfg-model"
    assert argv2[argv2.index("--agent") + 1] == "build"


async def test_argv_snapshot_no_auto_when_approval_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter(tmp_path, auto_approve=False)
    workdir = _workdir(tmp_path, "noauto")
    calls = install_fake_start_process(monkeypatch, FakeProc([], b"", 0))
    _ = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert "--auto" not in calls[0]["argv"]


# --- workdir validation (m3) -----------------------------------------------


def test_workdir_must_live_under_configured_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default-root adapter (^/app/projects/): /tmp/x rejected; nested ok;
    a custom workdir_root adapter builds its regex dynamically."""
    monkeypatch.setenv("BOB_HARNESS_API_KEY", "test-key")
    monkeypatch.delenv("BOB_HARNESS_WORKDIR", raising=False)
    default_adapter = OpencodeAdapter(load_config())
    with pytest.raises(ValueError, match="not under opencode workdir_root"):
        default_adapter._validate_workdir(RunSpec(prompt="x", workdir="/tmp/x"))
    with pytest.raises(ValueError, match="requires a workdir"):
        default_adapter._validate_workdir(RunSpec(prompt="x"))
    assert (
        default_adapter._validate_workdir(RunSpec(prompt="x", workdir="/app/projects/a/b"))
        == "/app/projects/a/b"
    )

    adapter = _adapter(tmp_path)
    assert (
        adapter._validate_workdir(RunSpec(prompt="x", workdir=_workdir(tmp_path)))
        == _workdir(tmp_path)
    )
    with pytest.raises(ValueError, match="not under opencode workdir_root"):
        adapter._validate_workdir(RunSpec(prompt="x", workdir="/tmp/elsewhere"))


def test_workdir_traversal_normalized_before_root_match(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Traversal is resolved BEFORE the root-prefix match (m3 hardening):
    ``/app/projects/../../etc/passwd`` (== /etc/passwd) is REJECTED; a ``..``
    that stays under the root is normalized and accepted as the resolved
    path; the exact configured root itself is rejected too."""
    monkeypatch.setenv("BOB_HARNESS_API_KEY", "test-key")
    default_adapter = OpencodeAdapter(load_config())
    with pytest.raises(ValueError, match="not under opencode workdir_root"):
        default_adapter._validate_workdir(
            RunSpec(prompt="x", workdir="/app/projects/../../etc/passwd")
        )
    with pytest.raises(ValueError, match="not under opencode workdir_root"):
        default_adapter._validate_workdir(RunSpec(prompt="x", workdir="/app/projects"))

    adapter = _adapter(tmp_path)
    escape = str(tmp_path / "projects" / ".." / "outside")
    with pytest.raises(ValueError, match="not under opencode workdir_root"):
        adapter._validate_workdir(RunSpec(prompt="x", workdir=escape))
    updown = str(tmp_path / "projects" / "a" / ".." / "b")
    assert adapter._validate_workdir(RunSpec(prompt="x", workdir=updown)) == str(
        tmp_path / "projects" / "b"
    )


# --- opencode.json pre-seed (F11) ------------------------------------------


async def test_preseed_creates_opencode_json_when_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "seed")
    install_fake_start_process(monkeypatch, FakeProc([], b"", 0))
    _ = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    written = json.loads((Path(workdir) / "opencode.json").read_text(encoding="utf-8"))
    assert written == _SEED
    assert preseed_opencode_json(Path(workdir)) is False
    assert (Path(workdir) / "opencode.json").is_file()
    _ = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]


async def test_preseed_never_overwrites_existing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter(tmp_path)
    workdir_str = _workdir(tmp_path, "keep")
    workdir = Path(workdir_str)
    workdir.mkdir(parents=True)
    existing = workdir / "opencode.json"
    existing.write_text('{"permission": {"bash": "deny"}}\n', encoding="utf-8")
    before = existing.read_bytes()
    install_fake_start_process(monkeypatch, FakeProc([], b"", 0))
    _ = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir_str))]
    assert existing.read_bytes() == before


# --- NDJSON parse (recorded fixture) ---------------------------------------


def _event_stream(lines: list[bytes], exit_code: int = 0, **kwargs: object) -> FakeProc:
    stderr_chunks = kwargs.pop("stderr", b"")  # type: ignore[return-value]
    return FakeProc(lines, stderr_chunks, exit_code=exit_code, **kwargs)  # type: ignore[arg-type]


async def test_ndjson_parse_recorded_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """opencode-events.jsonl: step noise skipped, tool surfaced, text chunked,
    final = joined text parts with the fixture sessionID."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "events")
    install_fake_start_process(
        monkeypatch, _event_stream(fixture_lines("opencode-events.jsonl"))
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert [event.kind for event in events] == ["started", "tool", "chunk", "final"]
    assert events[1].tool_name == "bash"
    assert events[1].tool_brief == "echo THIRD_MARKER"
    assert events[2].text == "THIRD_MARKER"
    assert events[3].final_text == "THIRD_MARKER"
    assert events[3].final_answer == "THIRD_MARKER"
    assert events[3].session_ref == "ses_e2e14039effe1cwxrU6lI5Tb4W"


async def test_ndjson_parse_live_probe_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """opencode-live-probe.out: fresh run -> final PROBE_OK + sessionID."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "probe")
    install_fake_start_process(
        monkeypatch, _event_stream(fixture_lines("opencode-live-probe.out"))
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert [event.kind for event in events] == ["started", "chunk", "final"]
    assert events[1].text == "PROBE_OK"
    assert events[2].final_text == "PROBE_OK"
    assert events[2].final_answer == "PROBE_OK"
    assert events[2].session_ref == "ses_e2e152e36ffe9Mn2MUCCEG6vuA"


async def test_f5_multistep_text_parts_separated_and_final_answer_isolated(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F5: a reviewer that narrates between tool calls (opencode-multistep-
    review.jsonl, one text part per step, own part id/messageID) yields a
    final_text whose text parts are separated by a blank line (no glued
    "...quickly.Let me verify...") and a ``final_answer`` holding only the text
    emitted after the last tool_use."""
    adapter = _adapter(tmp_path)
    install_fake_start_process(
        monkeypatch, _event_stream(fixture_lines("opencode-multistep-review.jsonl"))
    )
    events = [
        event async for event in adapter.run(RunSpec(prompt="go", workdir=_workdir(tmp_path, "rv")))
    ]
    assert [e.kind for e in events] == [
        "started",
        "chunk",
        "tool",
        "chunk",
        "tool",
        "chunk",
        "tool",
        "chunk",
        "final",
    ]
    final = events[-1]
    texts = [e.text for e in events if e.kind == "chunk"]
    assert final.final_text == "\n\n".join(texts)
    assert "quickly.Let me" not in final.final_text
    assert final.final_text.endswith("before final verdict:\n\nNO_ISSUES")
    assert final.final_answer == "NO_ISSUES"


async def test_f5_final_answer_joins_parts_of_last_message_without_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No tool_use at all: final_answer = the text parts of the LAST assistant
    message (earlier messages are interim narration); several parts of that
    message are blank-line separated."""
    adapter = _adapter(tmp_path)
    lines = opencode_ndjson(
        [
            [("text", "Thinking about the plan.")],
            [("text", "# Plan"), ("text", "1. do it")],
        ]
    )
    install_fake_start_process(monkeypatch, _event_stream(lines))
    events = [
        event async for event in adapter.run(RunSpec(prompt="go", workdir=_workdir(tmp_path, "pl")))
    ]
    final = events[-1]
    assert final.kind == "final"
    assert final.final_text == "Thinking about the plan.\n\n# Plan\n\n1. do it"
    assert final.final_answer == "# Plan\n\n1. do it"


async def test_f5_final_answer_none_when_run_ends_with_tool_use(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No text after the last tool_use -> no isolated answer (consumers fall
    back to final_text)."""
    adapter = _adapter(tmp_path)
    lines = opencode_ndjson([[("text", "Writing the file."), ("tool", "touch a")]])
    install_fake_start_process(monkeypatch, _event_stream(lines))
    events = [
        event async for event in adapter.run(RunSpec(prompt="go", workdir=_workdir(tmp_path, "tl")))
    ]
    assert events[-1].final_text == "Writing the file."
    assert events[-1].final_answer is None


async def test_started_event_carries_session_ref_before_any_other_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The first sessionID (on step_start) surfaces as ONE early ``started``
    event, before any other event, so a stall-killed run still has a ref."""
    adapter = _adapter(tmp_path)
    install_fake_start_process(monkeypatch, _event_stream(fixture_lines("opencode-events.jsonl")))
    events = [e async for e in adapter.run(RunSpec(prompt="go", workdir=_workdir(tmp_path, "st")))]
    assert events[0].kind == "started"
    assert events[0].session_ref == "ses_e2e14039effe1cwxrU6lI5Tb4W"
    assert [e.kind for e in events].count("started") == 1


async def test_cancelled_run_kills_child_and_ledgers_error(tmp_path: Path) -> None:
    """Stall watchdog / consumer cancel: the child is killpg'd and the ledger
    row carries an honest ``cancelled by harness`` error."""
    adapter = _adapter(tmp_path)
    adapter._build_argv = lambda spec, wd: ["/bin/sleep", "30"]  # type: ignore[method-assign]
    agen = adapter.run(RunSpec(prompt="x", workdir=_workdir(tmp_path, "cx"))).__aiter__()
    task = asyncio.ensure_future(agen.__anext__())
    await asyncio.sleep(0.5)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["exit_code"] in (-15, -9)
    assert row["error"].startswith("cancelled by harness")


async def test_closed_stream_kills_child(tmp_path: Path) -> None:
    """fix-blocked-sessions R5: the gateway closes the stream (aclosing) when a
    /stop lands while the run is suspended at a yield; the child is killpg'd."""
    adapter = _adapter(tmp_path)
    adapter._build_argv = lambda spec, wd: [  # type: ignore[method-assign]
        "/bin/sh",
        "-c",
        "echo not-json; exec /bin/sleep 30",
    ]
    agen = adapter.run(RunSpec(prompt="x", workdir=_workdir(tmp_path, "ac"))).__aiter__()
    first = await asyncio.wait_for(agen.__anext__(), timeout=5)
    assert first.kind == "system"
    await asyncio.wait_for(agen.aclose(), timeout=10)
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["exit_code"] in (-15, -9)


async def test_f3_garbage_line_relayed_as_system_raw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Garbage stdout line -> system(raw) event, stream continues (F3)."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "garbage")
    install_fake_start_process(
        monkeypatch,
        _event_stream(
            [
                b"this is not json at all\n",
                *fixture_lines("opencode-live-probe.out"),
            ]
        ),
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    kinds = [event.kind for event in events]
    assert kinds == ["system", "started", "chunk", "final"]
    assert events[0].raw == "this is not json at all"


async def test_f3_unknown_type_relayed_as_system_raw(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "unknown")
    install_fake_start_process(
        monkeypatch, _event_stream([b'{"type":"mystery","sessionID":"ses_xyz"}\n'])
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    kinds = [event.kind for event in events]
    assert kinds == ["started", "system", "final"]
    assert events[0].session_ref == "ses_xyz"
    assert events[1].raw == '{"type":"mystery","sessionID":"ses_xyz"}'
    assert events[2].session_ref == "ses_xyz"


async def test_tool_brief_falls_back_to_input_preview(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "brief")
    install_fake_start_process(
        monkeypatch,
        _event_stream(
            [
                json.dumps(
                    {
                        "type": "tool_use",
                        "sessionID": "s1",
                        "part": {
                            "type": "tool",
                            "tool": "bash",
                            "state": {"input": {"cmd": "x" * 200}},
                        },
                    }
                ).encode() + b"\n"
            ]
        ),
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert events[0].kind == "started"
    tool = events[1]
    assert tool.kind == "tool" and tool.tool_name == "bash"
    assert tool.tool_brief is not None and len(tool.tool_brief) <= 80


# --- failures, watchdog ----------------------------------------------------


async def test_error_event_maps_to_failed_and_stops(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Failure probe error line: failed(error text), no final, ledger error."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "err")
    calls = install_fake_start_process(
        monkeypatch, _event_stream(fixture_lines("opencode-failure-probe.out"))
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert [event.kind for event in events] == ["started", "failed"]
    assert (
        events[-1].error == "Unexpected server error. Check server logs for details."
    )
    assert events[-1].exit_code is None
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["agent"] == "opencode"
    assert row["argv_redacted"] == calls[0]["argv"]
    assert row["error"] == events[-1].error
    assert "duration_s" in row and "ts" in row


async def test_failure_probe_real_stderr_reaches_failed_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Committed failure-probe fixtures end-to-end: the .out stdout (with its
    type=error event), the .err logfmt stderr (real bytes of the failing
    run) and exit_code=1. The failed event error keeps the error-event
    message AND appends the real stderr, which names the actual cause the
    event message hides (``ProviderModelNotFoundError: Model not found:
    totally/bogus-model-xyz.``)."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "stderrprobe")
    install_fake_start_process(
        monkeypatch,
        _event_stream(
            fixture_lines("opencode-failure-probe.out"),
            stderr=fixture_bytes("opencode-failure-probe.err"),
            exit_code=1,
        ),
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert [event.kind for event in events] == ["started", "failed"]
    failed = events[-1]
    assert failed.error is not None
    assert failed.error.startswith(
        "Unexpected server error. Check server logs for details.: "
    )
    assert (
        "ProviderModelNotFoundError: Model not found: totally/bogus-model-xyz."
        in failed.error
    )
    assert failed.exit_code is None  # error-event failure carries no exit code
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["error"] == failed.error


async def test_malformed_error_event_falls_back_to_placeholder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A malformed ``type=error`` event with no error payload still produces
    the placeholder text (empty error strings are never emitted)."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "noerror")
    install_fake_start_process(
        monkeypatch, _event_stream([b'{"type":"error","sessionID":"ses_z"}\n'])
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert [event.kind for event in events] == ["started", "failed"]
    assert events[-1].error == "unknown opencode error"


async def test_f1_nonzero_exit_maps_to_failed_with_stderr_tail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Nonzero exit WITHOUT an error event: final still emitted, then failed."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "exit1")
    stderr = b"X" * 300 + b"Model not found: bogus." + b"Z" * 300
    install_fake_start_process(
        monkeypatch,
        _event_stream(
            fixture_lines("opencode-live-probe.out"),
            stderr=stderr,
            exit_code=1,
        ),
    )
    events = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    assert [event.kind for event in events] == ["started", "chunk", "final", "failed"]
    failed = events[-1]
    assert failed.exit_code == 1
    assert len(failed.error or "") > 500  # includes the prefix; tail alone <= 500
    assert failed.error == f"opencode exited with code 1: {stderr.decode()[-500:]}"
    assert "Model not found: bogus." in (failed.error or "")


async def test_f2_watchdog_timeout_kills_sleeping_child(
    tmp_path: Path,
) -> None:
    """Real /bin/sleep 30 in a tmp workdir; 1s budget -> failed 'timeout after 1s'."""
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "timeout")
    adapter._build_argv = lambda spec, wd: ["/bin/sleep", "30"]  # type: ignore[method-assign]
    started = time.monotonic()
    events = [
        event
        async for event in adapter.run(
            RunSpec(prompt="ignored", workdir=workdir, timeout_s=1)
        )
    ]
    assert time.monotonic() - started < 5
    assert [event.kind for event in events] == ["failed"]
    assert events[-1].error == "timeout after 1s"
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["error"] == "timeout after 1s"
    assert row["exit_code"] == -15


async def test_f12_missing_bin_maps_to_failed(tmp_path: Path) -> None:
    adapter = _adapter(tmp_path, bin="/opt/definitely-not-here/opencode")
    workdir = _workdir(tmp_path, "missingbin")
    events = [
        event
        async for event in adapter.run(
            RunSpec(prompt="go", workdir=workdir, timeout_s=5)
        )
    ]
    failed = events[-1]
    assert events == [failed]
    assert failed.kind == "failed"
    assert failed.exit_code is None
    assert "failed to spawn opencode" in (failed.error or "")
    assert "No such file" in (failed.error or "")


# --- env allowlist (M-3, opencode flavor) -----------------------------------


def test_build_child_env_keeps_opencode_prefix_and_denies_harness() -> None:
    base_env = {
        "PATH": "/bin",
        "HOME": "/x",
        "TERM": "xterm",
        "OPENCODE_CONFIG": "/oc/config.json",
        "OPENCODE_API": "oc-secret",
        "BOB_HARNESS_API_KEY": "secret",
        "BOB_HARNESS_ROUTER_MODEL": "glm-x",
    }
    env = build_child_env(base_env, keep_prefixes=("OPENCODE_",))
    assert env["OPENCODE_CONFIG"] == "/oc/config.json"
    assert env["OPENCODE_API"] == "oc-secret"
    for kept in ("PATH", "HOME", "TERM"):
        assert env[kept] == base_env[kept]
    for denied in ("BOB_HARNESS_API_KEY", "BOB_HARNESS_ROUTER_MODEL"):
        assert denied not in env


def test_build_child_env_keeps_xdg_prefixes_for_opencode_children() -> None:
    # Task 23: opencode's config + state live under /opt/data/opencode and are
    # routed via XDG_* — the compose-level values must reach the opencode child
    # while harness secrets stay denied.
    base_env = {
        "PATH": "/bin",
        "HOME": "/x",
        "TERM": "xterm",
        "XDG_CONFIG_HOME": "/opt/data/opencode/config",
        "XDG_DATA_HOME": "/opt/data/opencode/data",
        "XDG_STATE_HOME": "/opt/data/opencode/state",
        "XDG_CACHE_HOME": "/opt/data/opencode/cache",
        "BOB_HARNESS_API_KEY": "secret",
    }
    env = build_child_env(base_env, keep_prefixes=("OPENCODE_", "XDG_"))
    for prefix in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
        assert env[prefix] == base_env[prefix]
    assert "BOB_HARNESS_API_KEY" not in env


async def test_spawn_env_forwards_opencode_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter = _adapter(tmp_path)
    workdir = _workdir(tmp_path, "envfwd")
    monkeypatch.setenv("OPENCODE_CONFIG", "/oc/config.json")
    monkeypatch.setenv("BOB_HARNESS_API_KEY", "topsecret")
    monkeypatch.setenv("XDG_DATA_HOME", "/opt/data/opencode/data")
    calls = install_fake_start_process(monkeypatch, FakeProc([], b"", 0))
    _ = [event async for event in adapter.run(RunSpec(prompt="go", workdir=workdir))]
    env = calls[0]["env"]
    assert env["OPENCODE_CONFIG"] == "/oc/config.json"
    assert env["XDG_DATA_HOME"] == "/opt/data/opencode/data"
    assert not any(key.startswith("BOB_HARNESS_") for key in env)


# --- session id helper ------------------------------------------------------


def test_extract_session_id_accepts_dict_and_text() -> None:
    assert extract_session_id({"sessionID": "ses_x"}) == "ses_x"
    assert extract_session_id({"type": "error"}) is None
    text = "\n".join(
        json.dumps({"sessionID": sid})
        for sid in ("ses_first", "ses_last")
    )
    assert extract_session_id(text) == "ses_last"
    assert extract_session_id("garbage\nmore garbage") is None


def test_registry_and_full_config_ctor_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BOB_HARNESS_API_KEY", "test-key")
    monkeypatch.setenv("BOB_HARNESS_DATA_DIR", str(tmp_path / "led"))
    adapter = get("opencode", load_config())
    assert isinstance(adapter, OpencodeAdapter)
    with pytest.raises(ValueError, match="persist_dir"):
        OpencodeAdapter(OpencodeAgentsConfig())


# --- smoke (belt-and-braces; the live probe already ran manually) -----------


@pytest.mark.smoke
async def test_live_opencode_run(tmp_path: Path) -> None:
    if os.environ.get("BOB_HARNESS_SMOKE_OPENCODE") != "1":
        pytest.skip("manual: real opencode CLI (set BOB_HARNESS_SMOKE_OPENCODE=1)")
    adapter = OpencodeAdapter(load_config(), persist_dir=tmp_path)
    events = [
        event
        async for event in adapter.run(
            RunSpec(
                prompt="Reply with exactly: PROBE_OK",
                workdir="/app/projects/harness-smoke-r4",
                timeout_s=300,
            )
        )
    ]
    finals = [event for event in events if event.kind == "final"]
    assert finals and events[-1].kind != "failed"
    assert finals[0].session_ref is not None


async def test_cancel_with_reason_ledgers_the_reason(tmp_path: Path) -> None:
    """The stall watchdog cancels with ``msg="stall"``; the ledger names it."""
    adapter = _adapter(tmp_path)
    adapter._build_argv = lambda spec, wd: ["/bin/sleep", "30"]  # type: ignore[method-assign]
    agen = adapter.run(RunSpec(prompt="x", workdir=_workdir(tmp_path, "cr"))).__aiter__()
    task = asyncio.ensure_future(agen.__anext__())
    await asyncio.sleep(0.5)
    task.cancel(msg="stall")
    with contextlib.suppress(asyncio.CancelledError):
        await task
    row = read_jsonl(tmp_path / "runs_ledger.jsonl")[-1]
    assert row["error"] == "cancelled by harness: stall"
