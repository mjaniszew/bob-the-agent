"""Terminal CLI tests (UI2 Task 2.7): ``bob-harness <command>`` is the terminal
surface of the harness command layer — it prints the command text, exits 0 on
success / 1 on a command error / 2 on a config error, and is read-only over
the data volume (never creates or touches session files) — except ``/clear``,
which deletes the sessions it names (task 26)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from bob_harness.cli import main
from bob_harness.config import HarnessConfig
from bob_harness.session_manager import SessionManager


def _make_session(cfg: HarnessConfig) -> str:
    async def _build() -> str:
        manager = SessionManager(cfg)
        session = await manager.get_or_create(title="Casual greeting")
        await session.append_event("user", {"text": "hi bob", "source": "web"})
        await session.append_event("router", {"agent": "hermes", "task_title": "Casual greeting"})
        await session.append_event("agent_final", {"text": "Yo! What can I help you with"})
        return session.id

    return asyncio.run(_build())


def _snapshot(root: Path) -> dict[str, int]:
    if not root.exists():
        return {}
    snap = {str(root): root.stat().st_mtime_ns}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            path = Path(dirpath) / name
            snap[str(path)] = path.stat().st_mtime_ns
    return snap


def test_sessions_empty(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["sessions"]) == 0
    assert capsys.readouterr().out.strip() == "no sessions yet"


def test_sessions_leading_slash(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["/sessions"]) == 0
    assert capsys.readouterr().out.strip() == "no sessions yet"


def test_sessions_lists_existing(
    cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = _make_session(cfg)
    assert main(["sessions"]) == 0
    out = capsys.readouterr().out
    assert "sessions (newest first)" in out
    assert sid in out and "Casual greeting" in out


def test_session_prints_history(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    sid = _make_session(cfg)
    assert main(["session", sid.lower()]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"resumed session {sid} — Casual greeting")
    assert "[you] hi bob" in out
    assert "[routed to hermes] Casual greeting" in out
    assert "Yo! What can I help you with" in out


def test_session_unknown(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["session", "ABCD2345"]) == 1
    assert "unknown session: ABCD2345" in capsys.readouterr().out


def test_new_not_available(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["new"]) == 1
    assert "not available in terminal" in capsys.readouterr().out


def test_no_args_prints_help(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "/sessions" in out and "/session" in out and "/status" in out
    assert "/new" not in out


def test_unknown_command(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["foo"]) == 1
    assert "unknown command /foo" in capsys.readouterr().out


def test_status(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["status"]) == 0
    assert "harness status" in capsys.readouterr().out


def test_config_error_exits_2(
    tmp_volume: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BOB_HARNESS_API_KEY", "")
    assert main(["sessions"]) == 2
    err = capsys.readouterr().err
    assert "configuration error" in err
    assert "BOB_HARNESS_API_KEY" in err


def _run_all(sid: str) -> None:
    for argv in (["sessions"], ["session", sid], ["status"], ["help"], [], ["new"], ["foo"]):
        main(argv)


def test_read_only_without_sessions_dir(
    cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    data_dir = Path(cfg.storage.data_dir)
    sessions_root = SessionManager(cfg).sessions_root
    assert not sessions_root.exists()
    before = _snapshot(data_dir)
    _run_all("ABCD2345")
    assert not sessions_root.exists(), "the CLI must never create sessions/"
    assert _snapshot(data_dir) == before


def test_read_only_with_sessions(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    sid = _make_session(cfg)
    data_dir = Path(cfg.storage.data_dir)
    before = _snapshot(data_dir)
    assert before, "fixture session was not written"
    _run_all(sid)
    assert _snapshot(data_dir) == before


# ----------------------------------------------------------------------
# Task 26: /clear is the one CLI command that writes (it deletes sessions)
# ----------------------------------------------------------------------
def _make_idle_session(cfg: HarnessConfig, title: str) -> str:
    async def _build() -> str:
        manager = SessionManager(cfg)
        session = await manager.get_or_create(title=title)
        await session.append_event("user", {"text": "hi", "source": "web"})
        for state in ("routing", "agent_running", "relaying", "idle"):
            await manager.move(session, state)
        return session.id

    return asyncio.run(_build())


def test_clear_by_id(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    sid = _make_session(cfg)
    root = SessionManager(cfg).sessions_root
    assert main(["clear", sid.lower()]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"cleared session {sid} — Casual greeting")
    assert "new conversation" not in out  # the terminal has no current session
    assert not (root / sid).exists()


def test_clear_without_target_is_usage_error(
    cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = _make_session(cfg)
    assert main(["clear"]) == 1
    assert capsys.readouterr().out.strip() == (
        "usage: /clear <id> | /clear <status> (the terminal has no current session)"
    )
    assert (SessionManager(cfg).sessions_root / sid).is_dir()


def test_clear_status_deletes_only_that_status(
    cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    first = _make_idle_session(cfg, "one")
    second = _make_idle_session(cfg, "two")
    created = _make_session(cfg)  # state "created": not idle, kept
    root = SessionManager(cfg).sessions_root
    assert main(["clear", "IDLE"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("cleared 2 idle sessions: ")
    assert first in out and second in out
    assert not (root / first).exists() and not (root / second).exists()
    assert (root / created).is_dir()
    assert main(["clear", "idle"]) == 0
    assert capsys.readouterr().out.strip() == "no idle sessions to clear"


def test_clear_unknown_target(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["clear", "ZZZZ2345"]) == 1
    assert "unknown session: ZZZZ2345" in capsys.readouterr().out
    assert main(["clear", "foo"]) == 1
    assert "unknown session id or status: foo" in capsys.readouterr().out


def test_help_lists_clear(cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["help"]) == 0
    assert "/clear [id|status]" in capsys.readouterr().out


def test_stop_is_not_a_terminal_command(
    cfg: HarnessConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["stop"]) == 1
    assert (
        "/stop is not available in terminal — run /stop from the web UI or Discord"
        in capsys.readouterr().out
    )
