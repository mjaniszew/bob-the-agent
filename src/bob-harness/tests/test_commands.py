"""Harness command layer: parsing, dispatch, builtins (never routed to agents)."""

from __future__ import annotations

import asyncio
import json

import pytest

from bob_harness.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    default_registry,
)
from bob_harness.config import HarnessConfig
from bob_harness.runs import RunRegistry
from bob_harness.session_manager import SessionManager


def ctx(
    cfg: HarnessConfig,
    manager: SessionManager,
    surface: str = "web",
    current: str | None = None,
    runs: RunRegistry | None = None,
) -> CommandContext:
    return CommandContext(
        cfg=cfg, manager=manager, surface=surface, current_session_id=current, runs=runs
    )


async def make_session(
    manager: SessionManager, title: str, *, channel: str | None = None, text: str = "hi"
) -> str:
    session = await manager.get_or_create(channel_handle=channel)
    session.rename(title)
    await session.append_event("user", {"text": text})
    await session.append_event("router", {"agent": "hermes", "task_title": title})
    await session.append_event(
        "agent_final", {"text": f"reply to {text}", "meta": {"agent": "hermes"}}
    )
    return session.id


def set_updated(manager: SessionManager, sid: str, updated: str) -> None:
    """Pin meta ``updated`` (seconds-precision stamps tie within one test)."""
    meta_path = manager.sessions_root / sid / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["updated"] = updated
    meta_path.write_text(json.dumps(meta), encoding="utf-8")


@pytest.mark.parametrize("text", ["hello", "/etc/hosts what is this", "  ", "/", "//x", "/9abc"])
async def test_not_command_shaped_returns_none(cfg, text) -> None:
    assert await default_registry().dispatch(text, ctx(cfg, SessionManager(cfg))) is None


async def test_unknown_command_is_error_not_routed(cfg) -> None:
    result = await default_registry().dispatch("/foo bar", ctx(cfg, SessionManager(cfg)))
    assert result is not None and result.ok is False
    assert "unknown command /foo" in result.text and "/help" in result.text


async def test_command_name_is_case_insensitive(cfg) -> None:
    result = await default_registry().dispatch("/HELP", ctx(cfg, SessionManager(cfg)))
    assert result is not None and result.ok and result.command == "help"


async def test_help_lists_surface_commands(cfg) -> None:
    web = await default_registry().dispatch("/help", ctx(cfg, SessionManager(cfg), "web"))
    term = await default_registry().dispatch("/help", ctx(cfg, SessionManager(cfg), "terminal"))
    for name in ("/help", "/sessions", "/session", "/new", "/status"):
        assert name in web.text
    assert "/new" not in term.text  # not available in the terminal


async def test_surface_restriction(cfg) -> None:
    result = await default_registry().dispatch("/new", ctx(cfg, SessionManager(cfg), "terminal"))
    assert result.ok is False and "not available in terminal" in result.text


async def test_sessions_lists_newest_first_and_marks_current(cfg) -> None:
    manager = SessionManager(cfg)
    older = await make_session(manager, "Older chat")
    newer = await make_session(manager, "Newer chat", channel="discord:42")
    set_updated(manager, older, "2026-11-30T14:02:00Z")
    set_updated(manager, newer, "2026-11-30T15:25:00Z")
    result = await default_registry().dispatch("/sessions", ctx(cfg, manager, current=older))
    lines = result.text.splitlines()
    assert result.ok and lines[0].startswith("sessions (newest first)")
    assert lines[1].startswith("  " + newer)
    assert "2026-11-30 15:25" in lines[1] and "discord" in lines[1] and "Newer chat" in lines[1]
    assert lines[2].startswith("* " + older) and "web" in lines[2] and "Older chat" in lines[2]
    assert [row["session_id"] for row in result.data["sessions"]] == [newer, older]
    assert [row["origin"] for row in result.data["sessions"]] == ["discord", "web"]


async def test_sessions_skips_archived(cfg) -> None:
    manager = SessionManager(cfg)
    kept = await make_session(manager, "kept")
    gone = await make_session(manager, "gone")
    meta_path = manager.sessions_root / gone / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["archived"] = True
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    result = await default_registry().dispatch("/sessions", ctx(cfg, manager))
    assert [row["session_id"] for row in result.data["sessions"]] == [kept]
    assert gone not in result.text


async def test_sessions_empty(cfg) -> None:
    result = await default_registry().dispatch("/sessions", ctx(cfg, SessionManager(cfg)))
    assert result.ok and result.text == "no sessions yet"


async def test_sessions_caps_at_20(cfg) -> None:
    manager = SessionManager(cfg)
    for index in range(22):
        await make_session(manager, f"chat {index}")
    result = await default_registry().dispatch("/sessions", ctx(cfg, manager))
    assert len(result.data["sessions"]) == 22
    assert len(result.text.splitlines()) == 1 + 20 + 1
    assert result.text.splitlines()[-1].strip() == "… 2 more"


@pytest.mark.parametrize(
    "arg_form", ['"{sid}"', "{sid}", "{low}", "'{sid}'", "\u201c{sid}\u201d", "\u2018{sid}\u2019"]
)
async def test_session_resume(cfg, arg_form) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Casual greeting", text="hi bob")
    result = await default_registry().dispatch(
        "/session " + arg_form.format(sid=sid, low=sid.lower()), ctx(cfg, manager)
    )
    assert result.ok and result.switch_session == sid
    # make_session never transitions, so the session is still in ``created``.
    assert result.text.splitlines()[0] == f"resumed session {sid} — Casual greeting (created)"
    assert "[you] hi bob" in result.text and "[routed to hermes] Casual greeting" in result.text
    assert "reply to hi bob" in result.text
    assert [e["kind"] for e in result.data["events"]] == ["user", "router", "agent_final"]
    assert result.data["session_id"] == sid and result.data["title"] == "Casual greeting"
    assert result.data["state"] == "created"


async def test_session_failed_final_is_marked(cfg) -> None:
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    await session.append_event("agent_final", {"text": "boom", "meta": {"failed": True}})
    result = await default_registry().dispatch(f"/session {session.id}", ctx(cfg, manager))
    assert "[error] boom" in result.text


async def test_session_stopped_final_is_neutral(cfg) -> None:
    """A user stop is not a failure: no [error] in the /session history."""
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    await session.append_event(
        "agent_final",
        {"text": "[stopped] stopped by user", "meta": {"failed": True, "stopped": True}},
    )
    result = await default_registry().dispatch(f"/session {session.id}", ctx(cfg, manager))
    assert "[stopped] stopped by user" in result.text.splitlines()
    assert "[error]" not in result.text


async def test_session_history_shows_response_part_only(cfg) -> None:
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    footer = "Resume this session with:\n  hermes --resume X1 -p simple\nSession:        X1"
    await session.append_event(
        "agent_final",
        {
            "text": f"Yo!\n{footer}",
            "meta": {"agent": "hermes", "response": "Yo!", "info": footer, "activity": []},
        },
    )
    await session.append_event(
        "agent_final", {"text": "legacy full text", "meta": {"agent": "hermes"}}
    )
    result = await default_registry().dispatch(f"/session {session.id}", ctx(cfg, manager))
    lines = result.text.splitlines()
    assert lines[1:] == ["Yo!", "legacy full text"]
    assert "Resume this session with" not in result.text


async def test_session_history_splits_legacy_final_footer(cfg) -> None:
    # A final recorded before the split existed (no meta.response) still
    # shows only the response part: the hermes footer is split off on the fly.
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    footer = "Resume this session with:\n  hermes --resume X1 -p simple\nSession:        X1"
    await session.append_event(
        "agent_final", {"text": f"Yo!\n{footer}", "meta": {"agent": "hermes"}}
    )
    result = await default_registry().dispatch(f"/session {session.id}", ctx(cfg, manager))
    assert result.text.splitlines()[1:] == ["Yo!"]
    assert "Resume this session with" not in result.text
    assert "Session:" not in result.text


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/session", 'usage: /session "<id>"'),
        ("/session nope!", "invalid session id: nope!"),
        ("/session ZZZZZZZZ", "unknown session: ZZZZZZZZ"),
    ],
)
async def test_session_errors(cfg, text, expected) -> None:
    result = await default_registry().dispatch(text, ctx(cfg, SessionManager(cfg)))
    assert result.ok is False and result.text == expected and result.switch_session is None


async def test_session_history_limit(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "t")
    for index in range(10):
        session = await manager.get_or_create(sid)
        await session.append_event("user", {"text": f"msg {index}"})
    c = CommandContext(
        cfg=cfg, manager=manager, surface="discord", current_session_id=None, history_limit=2
    )
    result = await default_registry().dispatch(f"/session {sid}", c)
    assert len(result.data["events"]) == 2 and "msg 9" in result.text and "msg 7" not in result.text


async def test_new_intent(cfg) -> None:
    result = await default_registry().dispatch("/new", ctx(cfg, SessionManager(cfg)))
    assert result.ok and result.new_session is True


async def test_status_runs_on_web(cfg) -> None:
    result = await default_registry().dispatch("/status", ctx(cfg, SessionManager(cfg)))
    assert result.ok and result.text.startswith("harness status — sessions:")


async def test_handlers_are_read_only(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "t")
    root = manager.sessions_root
    before = {p: p.stat().st_mtime_ns for p in root.rglob("*")}
    registry = default_registry()
    for text in ("/sessions", f"/session {sid}", "/status", "/help", "/new"):
        await registry.dispatch(text, ctx(cfg, SessionManager(cfg)))
    assert {p: p.stat().st_mtime_ns for p in root.rglob("*")} == before


async def test_custom_command_registration(cfg) -> None:
    registry = CommandRegistry()

    async def ping(context: CommandContext, args: str) -> CommandResult:
        return CommandResult(text=f"pong {args}".strip())

    registry.register("ping", ping, usage="/ping [text]", summary="liveness check")
    result = await registry.dispatch("/ping hi", ctx(cfg, SessionManager(cfg)))
    assert result.text == "pong hi" and result.command == "ping"
    with pytest.raises(ValueError):
        registry.register("ping", ping, usage="/ping", summary="dup")


# ----------------------------------------------------------------------
# Discord without an allowlist (untrusted): only Discord sessions visible
# ----------------------------------------------------------------------
def discord_ctx(cfg: HarnessConfig, manager: SessionManager, *, trusted: bool) -> CommandContext:
    return CommandContext(cfg=cfg, manager=manager, surface="discord", trusted=trusted)


async def test_untrusted_discord_sessions_only_lists_discord(cfg) -> None:
    manager = SessionManager(cfg)
    web = await make_session(manager, "Web chat")
    task = await make_session(manager, "Task run", channel="task:T1")
    dm = await make_session(manager, "Discord chat", channel="discord:42")
    result = await default_registry().dispatch(
        "/sessions", discord_ctx(cfg, manager, trusted=False)
    )
    assert [row["session_id"] for row in result.data["sessions"]] == [dm]
    assert web not in result.text and task not in result.text


async def test_untrusted_discord_session_refuses_non_discord(cfg) -> None:
    manager = SessionManager(cfg)
    web = await make_session(manager, "Web chat")
    dm = await make_session(manager, "Discord chat", channel="discord:42")
    refused = await default_registry().dispatch(
        f"/session {web}", discord_ctx(cfg, manager, trusted=False)
    )
    assert refused.ok is False and refused.switch_session is None
    assert refused.text == f"unknown session: {web}"
    allowed = await default_registry().dispatch(
        f"/session {dm}", discord_ctx(cfg, manager, trusted=False)
    )
    assert allowed.ok and allowed.switch_session == dm


async def test_trusted_discord_sees_all_sessions(cfg) -> None:
    manager = SessionManager(cfg)
    web = await make_session(manager, "Web chat")
    dm = await make_session(manager, "Discord chat", channel="discord:42")
    listed = await default_registry().dispatch(
        "/sessions", discord_ctx(cfg, manager, trusted=True)
    )
    assert {row["session_id"] for row in listed.data["sessions"]} == {web, dm}
    resumed = await default_registry().dispatch(
        f"/session {web}", discord_ctx(cfg, manager, trusted=True)
    )
    assert resumed.ok and resumed.switch_session == web


async def test_web_and_terminal_ignore_trust_flag(cfg) -> None:
    manager = SessionManager(cfg)
    web = await make_session(manager, "Web chat")
    for surface in ("web", "terminal"):
        c = CommandContext(cfg=cfg, manager=manager, surface=surface, trusted=False)
        result = await default_registry().dispatch("/sessions", c)
        assert [row["session_id"] for row in result.data["sessions"]] == [web]


async def test_session_archived_is_refused(cfg) -> None:
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    await session.append_event("user", {"text": "old"})
    await manager.move(session, "routing")
    await manager.move(session, "agent_running")
    await manager.move(session, "relaying")
    await manager.move(session, "idle")
    session.archive()
    result = await default_registry().dispatch(f"/session {session.id}", ctx(cfg, manager))
    assert result.ok is False
    assert result.text == f"session {session.id} is archived"
    assert result.switch_session is None


async def test_multiline_command_is_still_a_command(cfg) -> None:
    """``re.DOTALL``: everything after the name is args; /sessions ignores them."""
    assert CommandRegistry.parse("/sessions\nmore") == ("sessions", "more")
    result = await default_registry().dispatch("/sessions\nmore", ctx(cfg, SessionManager(cfg)))
    assert result is not None and result.ok and result.command == "sessions"
    assert result.text == "no sessions yet"


# ----------------------------------------------------------------------
# UI2b: declared command params (Discord slash options come from these)
# ----------------------------------------------------------------------
def test_session_declares_its_id_param() -> None:
    from bob_harness.commands import Param

    commands = {command.name: command for command in default_registry().commands_for("web")}
    assert commands["session"].params == (
        Param("id", "session id (8 chars, see /sessions)", True),
    )
    for name in ("help", "sessions", "new", "status"):
        assert commands[name].params == ()


def test_register_accepts_params() -> None:
    from bob_harness.commands import Param

    registry = CommandRegistry()

    async def echo(context: CommandContext, args: str) -> CommandResult:
        return CommandResult(text=args)

    registry.register(
        "echo", echo, usage="/echo <text>", summary="echo", params=(Param("text", "what", False),)
    )
    (command,) = registry.commands_for("web")
    assert command.params == (Param("text", "what", False),)


async def test_session_history_skips_empty_final(cfg) -> None:
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    await session.append_event("user", {"text": "hi"})
    await session.append_event(
        "agent_final",
        {"text": "", "meta": {"agent": "hermes", "response": "", "info": None, "activity": []}},
    )
    await session.append_event("user", {"text": "again"})
    result = await default_registry().dispatch(f"/session {session.id}", ctx(cfg, manager))
    assert result.text.split("\n")[1:] == ["[you] hi", "[you] again"]


async def test_session_history_shows_pipeline_status_milestones(cfg) -> None:
    """test-long-running-tasks: [status] milestones replay; periodic ticks do not."""
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    await session.append_event("user", {"text": "build it"})
    await session.append_event(
        "router", {"agent": "opencode", "task_title": "news app", "pipeline": "coding"}
    )
    for note in (
        "[status] pipeline coding run 1 started: plan(plan) → fix(build)",
        "[status] plan: running 1m00s, last activity: bash (3s ago)",
        "[status] phase plan finished in 2m10s",
    ):
        await session.append_event("system", {"note": note, "source": "status"})
    await session.append_event("system", {"note": "routed by fallback (keyword table)"})
    await session.append_event("agent_final", {"text": "done", "meta": {"agent": "opencode"}})
    result = await default_registry().dispatch(f"/session {session.id}", ctx(cfg, manager))
    assert result.text.splitlines()[1:] == [
        "[you] build it",
        "[routed to opencode] news app [pipeline coding]",
        "[status] pipeline coding run 1 started: plan(plan) → fix(build)",
        "[status] phase plan finished in 2m10s",
        "done",
    ]


# ---------------------------------------------------------------------------
# /clear (task 26)
# ---------------------------------------------------------------------------
def set_state(manager: SessionManager, sid: str, state: str) -> None:
    meta_path = manager.sessions_root / sid / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["state"] = state
    meta["archived"] = state == "archived"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")


def exists(manager: SessionManager, sid: str) -> bool:
    return (manager.sessions_root / sid).exists()


async def test_clear_by_id_deletes_other_session(cfg) -> None:
    manager = SessionManager(cfg)
    current, other = await make_session(manager, "cur"), await make_session(manager, "other")
    for sid in (current, other):
        set_state(manager, sid, "idle")
    result = await default_registry().dispatch(
        f'/clear "{other}"', ctx(cfg, manager, current=current)
    )
    assert result.ok and result.command == "clear" and not result.new_session
    assert result.text == f"cleared session {other} — other"
    assert result.data == {"cleared": [other], "status": None}
    assert not exists(manager, other) and exists(manager, current)


async def test_clear_by_id_of_current_starts_new(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "cur")
    set_state(manager, sid, "idle")
    result = await default_registry().dispatch(
        f"/clear {sid.lower()}", ctx(cfg, manager, current=sid)
    )
    assert result.ok and result.new_session
    assert result.text.endswith("\nnew conversation — your next message starts a fresh session")
    assert not exists(manager, sid)


async def test_clear_without_args_clears_current(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "cur")
    set_state(manager, sid, "idle")
    result = await default_registry().dispatch("/clear", ctx(cfg, manager, current=sid))
    assert result.ok and result.new_session and not exists(manager, sid)
    assert result.data["cleared"] == [sid]


async def test_clear_without_args_and_no_current_session(cfg) -> None:
    result = await default_registry().dispatch("/clear", ctx(cfg, SessionManager(cfg)))
    assert result.ok and not result.new_session
    assert result.text == "no active session — nothing to clear"


async def test_clear_without_args_never_bulk_deletes(cfg) -> None:
    """A status-shaped *current* id (web guard allows 'idle') is not a status."""
    manager = SessionManager(cfg)
    sid = await make_session(manager, "victim")
    set_state(manager, sid, "idle")
    result = await default_registry().dispatch("/clear", ctx(cfg, manager, current="idle"))
    assert not result.ok and exists(manager, sid)


async def test_clear_without_args_current_already_gone(cfg) -> None:
    result = await default_registry().dispatch(
        "/clear", ctx(cfg, SessionManager(cfg), current="ABCDEFGH")
    )
    assert result.ok and result.new_session and "no longer exists" in result.text
    assert result.data == {"cleared": [], "status": None}


async def test_clear_status_reports_busy_skips(cfg) -> None:
    manager = SessionManager(cfg)
    a, b = [await make_session(manager, t) for t in ("a", "b")]
    set_state(manager, a, "idle")
    set_state(manager, b, "idle")
    (await manager.get_or_create(b))._data["state"] = "agent_running"  # cached says busy
    result = await default_registry().dispatch("/clear idle", ctx(cfg, manager))
    assert result.data["cleared"] == [a] and "(1 busy, skipped)" in result.text
    assert exists(manager, b)


async def test_clear_without_args_in_terminal_is_usage_error(cfg) -> None:
    result = await default_registry().dispatch(
        "/clear", ctx(cfg, SessionManager(cfg), surface="terminal")
    )
    assert not result.ok
    assert result.text == (
        "usage: /clear <id> | /clear <status> (the terminal has no current session)"
    )


@pytest.mark.parametrize(
    "status", ["idle", "archived", "failed", "agent_failed", "created", "IDLE"]
)
async def test_clear_by_status_deletes_only_that_status(cfg, status) -> None:
    manager = SessionManager(cfg)
    hit1, hit2, keep = [await make_session(manager, t) for t in ("a", "b", "c")]
    set_state(manager, hit1, status.lower())
    set_state(manager, hit2, status.lower())
    set_state(manager, keep, "idle" if status.lower() != "idle" else "failed")
    result = await default_registry().dispatch(f"/clear {status}", ctx(cfg, manager))
    assert result.ok and sorted(result.data["cleared"]) == sorted([hit1, hit2])
    assert result.data["status"] == status.lower()
    assert f"cleared 2 {status.lower()} sessions" in result.text
    assert exists(manager, keep) and not exists(manager, hit1) and not exists(manager, hit2)


async def test_clear_status_including_current_starts_new(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "cur")
    set_state(manager, sid, "idle")
    result = await default_registry().dispatch("/clear idle", ctx(cfg, manager, current=sid))
    assert result.ok and result.new_session
    assert result.text == (
        f"cleared 1 idle session: {sid}\n"
        "new conversation — your next message starts a fresh session"
    )


async def test_clear_status_lists_at_most_twenty_ids(cfg) -> None:
    manager = SessionManager(cfg)
    ids = [await make_session(manager, f"s{i}") for i in range(22)]
    for sid in ids:
        set_state(manager, sid, "failed")
    result = await default_registry().dispatch("/clear failed", ctx(cfg, manager))
    assert result.text.startswith("cleared 22 failed sessions: ")
    assert result.text.endswith(", … 2 more") and len(result.data["cleared"]) == 22


async def test_clear_status_with_no_matches(cfg) -> None:
    result = await default_registry().dispatch("/clear archived", ctx(cfg, SessionManager(cfg)))
    assert result.ok and result.text == "no archived sessions to clear"
    assert result.data == {"cleared": [], "status": "archived"}


async def test_clear_archived_matches_archived_flag(cfg) -> None:
    """``archived`` also matches ``meta.archived == true`` whatever the state."""
    manager = SessionManager(cfg)
    sid = await make_session(manager, "old")
    set_state(manager, sid, "idle")
    meta_path = manager.sessions_root / sid / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["archived"] = True
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    result = await default_registry().dispatch("/clear archived", ctx(cfg, manager))
    assert result.data["cleared"] == [sid] and not exists(manager, sid)


@pytest.mark.parametrize("status", ["routing", "agent_running", "relaying", "Agent_Running"])
async def test_clear_busy_status_refused(cfg, status) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "busy")
    set_state(manager, sid, status.lower())
    result = await default_registry().dispatch(f"/clear {status}", ctx(cfg, manager))
    assert not result.ok and exists(manager, sid)
    assert result.text == (
        f"cannot clear busy sessions ({status.lower()}) — wait for the runs to finish"
    )


async def test_clear_busy_session_by_id_refused(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "busy")
    set_state(manager, sid, "agent_running")
    result = await default_registry().dispatch(f"/clear {sid}", ctx(cfg, manager))
    assert not result.ok
    assert result.text == (
        f"session {sid} is busy (agent_running) — try again when the run finishes"
    )
    assert exists(manager, sid)


async def test_status_name_wins_over_id_shape(cfg) -> None:
    """'archived' uppercases to a valid id shape; it must mean the status."""
    result = await default_registry().dispatch("/clear archived", ctx(cfg, SessionManager(cfg)))
    assert result.ok and result.data["status"] == "archived"


@pytest.mark.parametrize("arg", ["foo", "ABC", "../x"])
async def test_clear_unknown_target(cfg, arg) -> None:
    result = await default_registry().dispatch(f"/clear {arg}", ctx(cfg, SessionManager(cfg)))
    assert not result.ok
    assert result.text == (
        f"unknown session id or status: {arg} — statuses: "
        "agent_failed, archived, created, failed, idle"
    )


async def test_clear_unknown_id(cfg) -> None:
    result = await default_registry().dispatch("/clear ZZZZZZZZ", ctx(cfg, SessionManager(cfg)))
    assert not result.ok and result.text == "unknown session: ZZZZZZZZ"


async def test_untrusted_discord_clear_only_touches_discord_sessions(cfg) -> None:
    manager = SessionManager(cfg)
    web = await make_session(manager, "web")
    disc = await make_session(manager, "d", channel="discord:9")
    for sid in (web, disc):
        set_state(manager, sid, "idle")
    untrusted = CommandContext(cfg=cfg, manager=manager, surface="discord", trusted=False)
    refused = await default_registry().dispatch(f"/clear {web}", untrusted)
    assert refused.text == f"unknown session: {web}"
    result = await default_registry().dispatch("/clear idle", untrusted)
    assert result.data["cleared"] == [disc] and exists(manager, web)


async def test_help_lists_clear(cfg) -> None:
    for surface in ("web", "discord", "terminal"):
        result = await default_registry().dispatch(
            "/help", ctx(cfg, SessionManager(cfg), surface=surface)
        )
        assert "/clear [id|status]" in result.text and "delete" in result.text


async def test_clear_reports_os_error_without_raising(cfg, monkeypatch) -> None:
    import bob_harness.session_manager as sm

    manager = SessionManager(cfg)
    sid = await make_session(manager, "stuck")
    set_state(manager, sid, "idle")
    cached = await manager.get_or_create(sid)

    def boom(src, dst, *args, **kwargs):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(sm.os, "rename", boom)
    result = await default_registry().dispatch(f"/clear {sid}", ctx(cfg, manager))
    assert not result.ok
    assert result.text == f"could not delete session {sid}: Permission denied"
    # nothing was deleted: the session is still live, listed and loadable
    assert not cached.deleted
    assert (manager.sessions_root / sid / "meta.json").is_file()
    bulk = await default_registry().dispatch("/clear idle", ctx(cfg, manager))
    assert "busy" not in bulk.text


async def test_clear_succeeds_when_trash_cleanup_fails(cfg, monkeypatch) -> None:
    """The session already left sessions/: a failing rmtree of its trash copy
    is a logged warning, never a user-facing failure."""
    import bob_harness.session_manager as sm

    manager = SessionManager(cfg)
    sid = await make_session(manager, "stuck")
    set_state(manager, sid, "idle")

    def boom(path, *args, **kwargs):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(sm.shutil, "rmtree", boom)
    result = await default_registry().dispatch(f"/clear {sid}", ctx(cfg, manager))
    assert result.ok and result.data["cleared"] == [sid]
    assert not exists(manager, sid)


# ---------------------------------------------------------------------------
# fix-blocked-sessions: live run info (/session, /status) and /stop
# ---------------------------------------------------------------------------
async def _sleeper() -> None:
    await asyncio.sleep(60)


async def test_session_resume_busy_includes_run(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "agent_running")
    task = asyncio.create_task(_sleeper())
    try:
        manager.runs.register(sid, task, agent="opencode", pipeline="coding", surface="web")
        manager.runs.note_status(sid, "[status] phase 3/5 build — 4m")
        result = await default_registry().dispatch(f"/session {sid}", ctx(cfg, manager))
    finally:
        task.cancel()
    assert result.ok and result.switch_session == sid
    assert result.data["state"] == "agent_running"
    assert result.data["run"]["agent"] == "opencode"
    lines = result.text.splitlines()
    assert lines[0].startswith(f"resumed session {sid}")
    assert lines[1].startswith("agent running: opencode (pipeline coding) for ")
    assert "· last: [status] phase 3/5 build — 4m" in lines[1]


async def test_session_resume_busy_uses_ctx_runs(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "routing")
    other = SessionManager(cfg)  # a registry other than manager.runs
    other.runs.register_pending(sid, surface="discord")
    (manager.sessions_root / sid / "run.json").unlink()  # registry only
    result = await default_registry().dispatch(
        f"/session {sid}", ctx(cfg, manager, runs=other.runs)
    )
    assert result.data["run"] is not None and result.data["run"]["agent"] is None
    assert result.text.splitlines()[1].startswith("agent running: routing… for ")


async def test_session_resume_busy_without_registry_uses_run_json(cfg) -> None:
    writer = SessionManager(cfg)
    sid = await make_session(writer, "Long run")
    set_state(writer, sid, "agent_running")
    writer.runs.register(sid, None, agent="hermes", pipeline=None, surface="web")
    writer.runs.note_status(sid, "[status] step 1 done")
    fresh = SessionManager(cfg)  # terminal: another process, empty registry
    result = await default_registry().dispatch(f"/session {sid}", ctx(cfg, fresh, "terminal"))
    assert result.data["run"]["agent"] == "hermes"
    assert result.text.splitlines()[1].startswith("agent running: hermes for ")
    assert "· last: [status] step 1 done" in result.text


_UNOWNED_RUN = {
    "agent": None,
    "pipeline": None,
    "surface": None,
    "started_at": None,
    "elapsed_s": None,
    "last_status": None,
    "queued": 0,
    "owned": False,
}


async def test_session_resume_busy_unowned_gets_synthetic_run(cfg) -> None:
    """A busy session with no registry entry and no run.json (task loop /
    scheduler) still reports a (read-only) run."""
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Task run")
    set_state(manager, sid, "agent_running")
    (manager.sessions_root / sid / "run.json").unlink(missing_ok=True)
    result = await default_registry().dispatch(f"/session {sid}", ctx(cfg, SessionManager(cfg)))
    assert result.data["run"] == _UNOWNED_RUN
    assert result.text.splitlines()[1] == "agent running (task loop/scheduler)"


async def test_status_busy_unowned_current_session(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Task run")
    set_state(manager, sid, "agent_running")
    (manager.sessions_root / sid / "run.json").unlink(missing_ok=True)
    result = await default_registry().dispatch("/status", ctx(cfg, manager, current=sid))
    assert result.text.endswith(f"\nsession {sid}: agent running (task loop/scheduler)")


async def test_session_resume_idle_has_no_run(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Done")
    set_state(manager, sid, "idle")
    # a leftover run.json of an idle session is ignored
    (manager.sessions_root / sid / "run.json").write_text(
        json.dumps({"agent": "hermes", "elapsed_s": 3}), encoding="utf-8"
    )
    result = await default_registry().dispatch(f"/session {sid}", ctx(cfg, manager))
    assert result.data["run"] is None
    assert "agent running" not in result.text


def test_run_line_formats() -> None:
    from bob_harness.commands.status import run_line

    assert run_line({"agent": "hermes", "elapsed_s": 45}) == "agent running: hermes for 45s"
    assert (
        run_line(
            {
                "agent": "opencode",
                "pipeline": "coding",
                "elapsed_s": 4 * 60 + 10,
                "last_status": "[status] phase 2/5",
                "queued": 2,
            }
        )
        == "agent running: opencode (pipeline coding) for 4m · last: [status] phase 2/5 · 2 queued"
    )
    assert run_line({"agent": None, "elapsed_s": 3}) == "agent running: routing… for 3s"
    assert run_line({"agent": "hermes", "elapsed_s": 72 * 60}) == "agent running: hermes for 1h12m"
    assert run_line({"agent": "hermes"}) == "agent running: hermes"
    assert run_line(_UNOWNED_RUN) == "agent running (task loop/scheduler)"
    assert run_line({**_UNOWNED_RUN, "agent": "hermes"}) == "agent running (task loop/scheduler)"
    # an owned snapshot without a start time renders without a duration
    assert run_line({"agent": "hermes", "started_at": None, "elapsed_s": None}) == (
        "agent running: hermes"
    )


async def test_status_adds_current_session_run_line(cfg) -> None:
    from bob_harness.commands.status import build_status, run_line

    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "agent_running")
    task = asyncio.create_task(_sleeper())
    try:
        manager.runs.register(sid, task, agent="hermes", pipeline=None, surface="web")
        manager.runs.note_status(sid, "[status] step 2")
        result = await default_registry().dispatch("/status", ctx(cfg, manager, current=sid))
        expected = f"{build_status(cfg)}\nsession {sid}: {run_line(manager.runs.snapshot(sid))}"
    finally:
        task.cancel()
    assert result.ok and result.text == expected
    assert result.text.endswith(f"\nsession {sid}: agent running: hermes for 0s · last: [status] step 2")


async def test_status_reads_run_json_in_another_process(cfg) -> None:
    writer = SessionManager(cfg)
    sid = await make_session(writer, "Long run")
    set_state(writer, sid, "agent_running")
    writer.runs.register(sid, None, agent="opencode", pipeline="coding", surface="web")
    result = await default_registry().dispatch(
        "/status", ctx(cfg, SessionManager(cfg), current=sid)
    )
    assert f"\nsession {sid}: agent running: opencode (pipeline coding) for " in result.text


async def test_status_idle_current_is_unchanged(cfg) -> None:
    from bob_harness.commands.status import build_status

    manager = SessionManager(cfg)
    sid = await make_session(manager, "Done")
    set_state(manager, sid, "idle")
    result = await default_registry().dispatch("/status", ctx(cfg, manager, current=sid))
    assert result.text == build_status(cfg)
    none = await default_registry().dispatch("/status", ctx(cfg, manager, current="idle"))
    assert none.text == build_status(cfg)


async def test_stop_without_current_session(cfg) -> None:
    result = await default_registry().dispatch("/stop", ctx(cfg, SessionManager(cfg)))
    assert result.ok is False and result.text == "no session to stop"


async def test_stop_idle_current_session(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Done")
    set_state(manager, sid, "idle")
    result = await default_registry().dispatch("/stop", ctx(cfg, manager, current=sid))
    assert result.ok is False and result.text == f"nothing running in session {sid}"


async def test_stop_cancels_running_task_and_drops_queue(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "agent_running")
    task = asyncio.create_task(_sleeper())
    manager.runs.register(sid, task, agent="hermes", pipeline=None, surface="web")
    manager.runs.enqueue(sid, "later")
    result = await default_registry().dispatch("/stop", ctx(cfg, manager, current=sid))
    assert task.cancelled()
    assert result.ok and result.command == "stop"
    assert result.text == (
        f'stopped the running agent in session {sid}\ndropped 1 queued message: "later"'
    )
    assert result.data == {"session_id": sid, "dropped": ["later"]}
    assert manager.runs.cancel_reason(sid) == "stopped by user"
    manager.runs.finish(sid, task)


async def test_stop_lists_several_dropped_messages_and_uses_ctx_runs(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "routing")
    runs = SessionManager(cfg).runs
    runs.register_pending(sid, surface="discord")
    runs.enqueue(sid, "a")
    runs.enqueue(sid, "b")
    result = await default_registry().dispatch(
        "/stop", ctx(cfg, manager, "discord", current=sid, runs=runs)
    )
    assert result.ok
    assert result.text.splitlines()[1] == 'dropped 2 queued messages: "a", "b"'


async def test_stop_without_queue_has_no_dropped_line(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "agent_running")
    task = asyncio.create_task(_sleeper())
    manager.runs.register(sid, task, agent="hermes", pipeline=None, surface="web")
    result = await default_registry().dispatch("/stop", ctx(cfg, manager, current=sid))
    assert result.text == f"stopped the running agent in session {sid}"
    assert result.data == {"session_id": sid, "dropped": []}
    manager.runs.finish(sid, task)


async def test_stop_settling_run_is_already_finishing(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "relaying")
    task = asyncio.create_task(_sleeper())
    try:
        manager.runs.register(sid, task, agent="hermes", pipeline=None, surface="web")
        manager.runs.mark_settling(sid)
        result = await default_registry().dispatch("/stop", ctx(cfg, manager, current=sid))
        assert not task.cancelled() and not task.done()
    finally:
        task.cancel()
    assert result.ok and result.text == f"the run in session {sid} is already finishing"
    assert result.data == {"session_id": sid, "dropped": []}


async def test_stop_task_loop_owned_run(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Task run")
    set_state(manager, sid, "agent_running")  # busy, no registry entry (D6)
    result = await default_registry().dispatch("/stop", ctx(cfg, manager, current=sid))
    assert result.ok is False
    assert result.text == "this run is owned by the task loop/scheduler — not stoppable from chat"


async def test_stop_not_on_terminal(cfg) -> None:
    assert "stop" not in {c.name for c in default_registry().commands_for("terminal")}
    result = await default_registry().dispatch("/stop", ctx(cfg, SessionManager(cfg), "terminal"))
    assert result.ok is False
    assert result.text == (
        "/stop is not available in terminal — run /stop from the web UI or Discord"
    )


async def test_help_lists_stop_on_web_and_discord(cfg) -> None:
    for surface in ("web", "discord"):
        result = await default_registry().dispatch("/help", ctx(cfg, SessionManager(cfg), surface))
        assert "/stop" in result.text


async def test_stop_truncates_dropped_messages_in_text_only(cfg) -> None:
    manager = SessionManager(cfg)
    sid = await make_session(manager, "Long run")
    set_state(manager, sid, "agent_running")
    task = asyncio.create_task(_sleeper())
    manager.runs.register(sid, task, agent="hermes", pipeline=None, surface="web")
    long = "word " * 30
    manager.runs.enqueue(sid, "two\n  lines\there")
    manager.runs.enqueue(sid, long)
    result = await default_registry().dispatch("/stop", ctx(cfg, manager, current=sid))
    manager.runs.finish(sid, task)
    shown = " ".join(long.split())[:60] + "…"
    assert result.text.splitlines()[1] == f'dropped 2 queued messages: "two lines here", "{shown}"'
    assert result.data["dropped"] == ["two\n  lines\there", long]
