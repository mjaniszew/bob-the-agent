"""Built-in harness commands: ``/help`` ``/sessions`` ``/session`` ``/new`` ``/status``.

Handlers are read-only over the session store: they read ``meta.json`` and
``transcript.jsonl`` directly (no :class:`~bob_harness.session.Session` is
loaded, so no writer is attached) and return *intents* (``switch_session``,
``new_session``) that each surface applies.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from bob_harness.commands.registry import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    Param,
)
from bob_harness.commands.status import build_status
from bob_harness.gateway.reply_format import split_reply
from bob_harness.persist import read_jsonl

__all__ = ["default_registry"]

_SESSION_ID_RE = re.compile(r"[A-Z2-7]{8}")
_SESSIONS_SHOWN = 20
_HISTORY_KINDS = frozenset({"user", "router", "agent_final"})
# Pipeline progress ticks ("[status] <phase>: running 5m00s, ...") stay out of
# the history (they would crowd the window); milestone status lines replay.
_STATUS_TICK_RE = re.compile(r"^\[status\] \S+: running ")
_UNTITLED = "(untitled)"
# straight and typographic quotes (phones and Discord autocorrect "" to “”)
_QUOTES = "\"'\u201c\u201d\u2018\u2019"


def _read_meta(path: Path) -> dict | None:
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def _origin(channel: object) -> str:
    handle = channel if isinstance(channel, str) else ""
    if handle.startswith("discord:"):
        return "discord"
    if handle.startswith("task:"):
        return "task"
    return "web"


def _visible(ctx: CommandContext, meta: dict) -> bool:
    """Untrusted Discord (no allowlist) only sees Discord-bound sessions."""
    if ctx.surface == "discord" and not ctx.trusted:
        return _origin(meta.get("channel")) == "discord"
    return True


def _short_time(stamp: object) -> str:
    """``2026-11-30T15:25:00Z`` -> ``2026-11-30 15:25``."""
    return str(stamp or "").replace("T", " ")[:16]


async def _sessions(ctx: CommandContext, args: str) -> CommandResult:
    root = ctx.manager.sessions_root
    keyed: list[tuple[str, int, dict]] = []
    if root.is_dir():
        for directory in root.iterdir():
            if not directory.is_dir():
                continue
            meta_path = directory / "meta.json"
            meta = _read_meta(meta_path)
            if meta is None or meta.get("archived") or not _visible(ctx, meta):
                continue
            try:
                mtime = meta_path.stat().st_mtime_ns
            except OSError:
                mtime = 0
            row = {
                "session_id": str(meta.get("session_id") or directory.name),
                "state": meta.get("state"),
                "title": meta.get("title"),
                "updated": meta.get("updated"),
                "origin": _origin(meta.get("channel")),
            }
            # meta ``updated`` has seconds precision; the file mtime breaks ties.
            keyed.append((str(row["updated"] or ""), mtime, row))
    keyed.sort(key=lambda item: (item[0], item[1]), reverse=True)
    rows = [row for _, _, row in keyed]
    if not rows:
        return CommandResult(text="no sessions yet", data={"sessions": []})
    lines = ['sessions (newest first) — resume with /session "<id>":']
    for row in rows[:_SESSIONS_SHOWN]:
        mark = "*" if row["session_id"] == ctx.current_session_id else " "
        lines.append(
            f"{mark} {row['session_id']}  {row['state'] or '?'!s:<6} "
            f"{_short_time(row['updated'])}  {row['origin']:<8} {row['title'] or _UNTITLED}"
        )
    if len(rows) > _SESSIONS_SHOWN:
        lines.append(f"  … {len(rows) - _SESSIONS_SHOWN} more")
    return CommandResult(text="\n".join(lines), data={"sessions": rows})


def _history_event(event: dict) -> bool:
    kind = event.get("kind")
    if kind in _HISTORY_KINDS:
        return True
    data = event.get("data")
    if kind != "system" or not isinstance(data, dict) or data.get("source") != "status":
        return False
    return _STATUS_TICK_RE.match(str(data.get("note", ""))) is None


def _render_event(event: dict) -> str:
    data = event.get("data")
    data = data if isinstance(data, dict) else {}
    kind = event.get("kind")
    if kind == "user":
        return f"[you] {data.get('text', '')}"
    if kind == "router":
        line = f"[routed to {data.get('agent', '?')}] {data.get('task_title') or ''}".rstrip()
        return line + (f" [pipeline {data['pipeline']}]" if data.get("pipeline") else "")
    if kind == "system":
        return str(data.get("note", ""))  # pipeline [status] line (already prefixed)
    meta = data.get("meta")
    meta = meta if isinstance(meta, dict) else {}
    text = str(data.get("text", ""))
    if meta.get("failed"):
        return f"[error] {text}"
    # UI improvement 3: show only the user-facing part when the final carries
    # the split (the hermes footer/activity stay out of chat history).
    # Legacy finals (recorded before the split) are split on the fly.
    response = meta.get("response")
    return response if isinstance(response, str) else split_reply(text).response


async def _session(ctx: CommandContext, args: str) -> CommandResult:
    raw = args.strip().strip(_QUOTES).strip()
    if not raw:
        return CommandResult(text='usage: /session "<id>"', ok=False)
    session_id = raw.upper()
    if _SESSION_ID_RE.fullmatch(session_id) is None:
        return CommandResult(text=f"invalid session id: {raw}", ok=False)
    directory = ctx.manager.sessions_root / session_id
    meta = _read_meta(directory / "meta.json")
    if meta is None or not _visible(ctx, meta):  # never leak existence
        return CommandResult(text=f"unknown session: {session_id}", ok=False)
    if meta.get("archived"):
        return CommandResult(text=f"session {session_id} is archived", ok=False)
    try:
        transcript = read_jsonl(directory / "transcript.jsonl")
    except (OSError, ValueError):
        transcript = []
    events = [event for event in transcript if _history_event(event)]
    events = events[-ctx.history_limit :] if ctx.history_limit > 0 else []
    title = meta.get("title")
    state = meta.get("state")
    lines = [f"resumed session {session_id} — {title or _UNTITLED} ({state})"]
    # An empty agent reply renders as "" and is skipped (no blank history line).
    lines.extend(line for line in map(_render_event, events) if line)
    return CommandResult(
        text="\n".join(lines),
        switch_session=session_id,
        data={"session_id": session_id, "title": title, "state": state, "events": events},
    )


async def _new(ctx: CommandContext, args: str) -> CommandResult:
    return CommandResult(
        text="new conversation — your next message starts a fresh session", new_session=True
    )


async def _status(ctx: CommandContext, args: str) -> CommandResult:
    return CommandResult(text=build_status(ctx.cfg))


def default_registry() -> CommandRegistry:
    """A registry holding every built-in command (``/help`` lists its own registry)."""
    registry = CommandRegistry()

    async def _help(ctx: CommandContext, args: str) -> CommandResult:
        lines = ["commands:"]
        lines.extend(
            f"  {command.usage:<18} {command.summary}"
            for command in registry.commands_for(ctx.surface)
        )
        return CommandResult(text="\n".join(lines))

    registry.register("help", _help, usage="/help", summary="list available commands")
    registry.register(
        "sessions", _sessions, usage="/sessions", summary="list recent sessions (newest first)"
    )
    registry.register(
        "session",
        _session,
        usage='/session "<id>"',
        summary="resume a session by id",
        params=(Param("id", "session id (8 chars, see /sessions)", True),),
    )
    registry.register(
        "new",
        _new,
        usage="/new",
        summary="start a fresh conversation",
        surfaces=frozenset({"web", "discord"}),
    )
    registry.register("status", _status, usage="/status", summary="harness status report")
    return registry
