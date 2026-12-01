"""Harness command layer: parsing, dispatch, builtins (never routed to agents)."""

from __future__ import annotations

import json

import pytest

from bob_harness.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    default_registry,
)
from bob_harness.config import HarnessConfig
from bob_harness.session_manager import SessionManager


def ctx(
    cfg: HarnessConfig,
    manager: SessionManager,
    surface: str = "web",
    current: str | None = None,
) -> CommandContext:
    return CommandContext(cfg=cfg, manager=manager, surface=surface, current_session_id=current)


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
