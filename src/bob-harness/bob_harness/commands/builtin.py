"""Built-in harness commands: ``/help`` ``/sessions`` ``/session`` ``/new``
``/clear`` ``/status`` ``/stop``.

Handlers read ``meta.json`` and ``transcript.jsonl`` directly (no
:class:`~bob_harness.session.Session` is loaded, so no writer is attached)
and return *intents* (``switch_session``, ``new_session``) that each surface
applies. The one mutation is ``/clear``: it deletes sessions through
:meth:`~bob_harness.session_manager.SessionManager.delete` (validated,
busy-safe, registry-evicting) and returns ``new_session`` when the caller's
current session was among the deleted ones. ``/stop`` cancels the current
session's run through the shared :class:`~bob_harness.runs.RunRegistry`; the
surface's run task writes the transcript note and moves the state.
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
from bob_harness.commands.status import build_status, run_line
from bob_harness.errors import SessionBusyError
from bob_harness.gateway.reply_format import split_reply
from bob_harness.persist import read_jsonl
from bob_harness.pipelines import is_status_tick
from bob_harness.runs import read_run_snapshot, unowned_run_snapshot
from bob_harness.session import BUSY_STATES, STATES

__all__ = ["default_registry"]

_SESSION_ID_RE = re.compile(r"[A-Z2-7]{8}")
_SESSIONS_SHOWN = 20
_HISTORY_KINDS = frozenset({"user", "router", "agent_final"})
_UNTITLED = "(untitled)"
# straight and typographic quotes (phones and Discord autocorrect "" to “”)
_QUOTES = "\"'\u201c\u201d\u2018\u2019"
_CLEAR_LISTED = 20
_CLEARABLE_STATES = sorted(STATES - BUSY_STATES)
_NEW_LINE = "new conversation — your next message starts a fresh session"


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
    # Pipeline progress ticks are not persisted any more; any older ones stay
    # out of the history (they would crowd the window). Milestone status lines
    # replay.
    kind = event.get("kind")
    if kind in _HISTORY_KINDS:
        return True
    data = event.get("data")
    if kind != "system" or not isinstance(data, dict) or data.get("source") != "status":
        return False
    return not is_status_tick(str(data.get("note", "")))


def _run_snapshot(ctx: CommandContext, session_id: str, meta: dict | None = None) -> dict | None:
    """Live run of a session: the in-process registry, else the ``run.json``
    snapshot (the terminal CLI is another process) — the latter only while
    the session's meta state is busy (a leftover file is ignored), else a
    read-only ``owned: false`` stand-in (task loop / scheduler). ``meta``
    is read from disk when not given."""
    snapshot = ctx.run_registry().snapshot(session_id)
    if snapshot is not None:
        return snapshot
    directory = ctx.manager.sessions_root / session_id
    if meta is None:
        meta = _read_meta(directory / "meta.json")
    if meta is None or meta.get("state") not in BUSY_STATES:
        return None
    # Busy without an entry or run.json: the task loop / scheduler runs it.
    return read_run_snapshot(directory) or unowned_run_snapshot()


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
    if meta.get("stopped"):  # a user stop is not a failure (checked first)
        return text if text.startswith("[stopped]") else f"[stopped] {text or 'stopped by user'}"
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
    run = _run_snapshot(ctx, session_id, meta) if state in BUSY_STATES else None
    lines = [f"resumed session {session_id} — {title or _UNTITLED} ({state})"]
    if run is not None:
        lines.append(run_line(run))
    # An empty agent reply renders as "" and is skipped (no blank history line).
    lines.extend(line for line in map(_render_event, events) if line)
    return CommandResult(
        text="\n".join(lines),
        switch_session=session_id,
        data={
            "session_id": session_id,
            "title": title,
            "state": state,
            "events": events,
            "run": run,
        },
    )


async def _new(ctx: CommandContext, args: str) -> CommandResult:
    return CommandResult(text=_NEW_LINE, new_session=True)


class _ClearRefused(Exception):
    """One session could not be cleared; ``busy`` tells bulk skips apart."""

    def __init__(self, text: str, *, busy: bool = False) -> None:
        super().__init__(text)
        self.text = text
        self.busy = busy


def _clear_one(ctx: CommandContext, session_id: str) -> dict:
    """Delete one visible session and return its (pre-delete) meta; raises
    :class:`_ClearRefused` with the user-facing error otherwise."""
    meta = _read_meta(ctx.manager.sessions_root / session_id / "meta.json")
    if meta is None or not _visible(ctx, meta):  # never leak existence
        raise _ClearRefused(f"unknown session: {session_id}")
    try:
        ctx.manager.delete(session_id)
    except SessionBusyError as exc:
        raise _ClearRefused(
            f"session {session_id} is busy ({exc.state}) — try again when the run finishes",
            busy=True,
        ) from exc
    except ValueError as exc:
        raise _ClearRefused(f"unknown session: {session_id}") from exc
    except OSError as exc:
        raise _ClearRefused(
            f"could not delete session {session_id}: {exc.strerror or exc}"
        ) from exc
    return meta


def _cleared(
    ctx: CommandContext, text: str, cleared: list[str], status: str | None
) -> CommandResult:
    current = ctx.current_session_id in cleared
    return CommandResult(
        text=text + (f"\n{_NEW_LINE}" if current else ""),
        new_session=current,
        data={"cleared": cleared, "status": status},
    )


def _clear_by_id(ctx: CommandContext, session_id: str) -> CommandResult:
    try:
        meta = _clear_one(ctx, session_id)
    except _ClearRefused as exc:
        return CommandResult(text=exc.text, ok=False)
    title = meta.get("title") or _UNTITLED
    return _cleared(ctx, f"cleared session {session_id} — {title}", [session_id], None)


def _clear_current(ctx: CommandContext, current: str) -> CommandResult:
    # The current id is never a status (the web id guard accepts "idle").
    if _SESSION_ID_RE.fullmatch(current) is None:
        return CommandResult(text=f"unknown session: {current}", ok=False)
    if not (ctx.manager.sessions_root / current / "meta.json").is_file():
        # Already gone (cleared elsewhere): unstick the caller like /new.
        return CommandResult(
            text=f"session {current} no longer exists — nothing to clear\n{_NEW_LINE}",
            new_session=True,
            data={"cleared": [], "status": None},
        )
    return _clear_by_id(ctx, current)


def _clear_status(ctx: CommandContext, status: str) -> CommandResult:
    root = ctx.manager.sessions_root
    matches: list[str] = []
    if root.is_dir():
        for directory in sorted(root.iterdir()):
            if directory.is_symlink() or not directory.is_dir():
                continue
            meta = _read_meta(directory / "meta.json")
            if meta is None or not _visible(ctx, meta):
                continue
            state = "archived" if meta.get("archived") else meta.get("state")
            if state == status:
                matches.append(directory.name)
    cleared: list[str] = []
    busy = 0
    for session_id in matches:
        try:
            _clear_one(ctx, session_id)
        except _ClearRefused as exc:
            if exc.busy:  # vanished / undeletable: not counted as busy
                busy += 1
            continue
        cleared.append(session_id)
    skip_note = f" ({busy} busy, skipped)" if busy else ""
    if not cleared:
        return CommandResult(
            text=f"no {status} sessions to clear{skip_note}",
            data={"cleared": [], "status": status},
        )
    shown = ", ".join(cleared[:_CLEAR_LISTED])
    more = f", … {len(cleared) - _CLEAR_LISTED} more" if len(cleared) > _CLEAR_LISTED else ""
    noun = "session" if len(cleared) == 1 else "sessions"
    return _cleared(
        ctx, f"cleared {len(cleared)} {status} {noun}: {shown}{more}{skip_note}", cleared, status
    )


async def _clear(ctx: CommandContext, args: str) -> CommandResult:
    """``/clear`` (current session), ``/clear <status>`` (bulk; status names
    win over the id shape), ``/clear <id>``. Busy sessions are refused."""
    raw = args.strip().strip(_QUOTES).strip()
    if not raw:
        if ctx.surface == "terminal":
            return CommandResult(
                text="usage: /clear <id> | /clear <status> (the terminal has no current session)",
                ok=False,
            )
        if ctx.current_session_id is None:
            return CommandResult(text="no active session — nothing to clear")
        return _clear_current(ctx, ctx.current_session_id)
    status = raw.lower()
    if status in BUSY_STATES:
        return CommandResult(
            text=f"cannot clear busy sessions ({status}) — wait for the runs to finish", ok=False
        )
    if status in STATES:
        return _clear_status(ctx, status)
    session_id = raw.upper()
    if _SESSION_ID_RE.fullmatch(session_id) is None:
        return CommandResult(
            text=(
                f"unknown session id or status: {raw} — "
                f"statuses: {', '.join(_CLEARABLE_STATES)}"
            ),
            ok=False,
        )
    return _clear_by_id(ctx, session_id)


def _current_run(ctx: CommandContext) -> tuple[str, dict] | None:
    """``(id, snapshot)`` of the caller's current session when it has a live
    run (registry entry, else a ``run.json`` of a busy session)."""
    session_id = ctx.current_session_id
    if not session_id or _SESSION_ID_RE.fullmatch(session_id) is None:
        return None
    snapshot = _run_snapshot(ctx, session_id)
    return (session_id, snapshot) if snapshot is not None else None


async def _status(ctx: CommandContext, args: str) -> CommandResult:
    text = build_status(ctx.cfg)
    current = _current_run(ctx)
    if current is not None:
        session_id, snapshot = current
        text += f"\nsession {session_id}: {run_line(snapshot)}"
    return CommandResult(text=text)


_STOP_REASON = "stopped by user"
_DROPPED_SHOWN_CHARS = 60


def _short(text: str) -> str:
    """One-line preview of a dropped message (whitespace collapsed, 60 chars + …)."""
    flat = " ".join(text.split())
    return flat if len(flat) <= _DROPPED_SHOWN_CHARS else flat[:_DROPPED_SHOWN_CHARS] + "…"


async def _stop(ctx: CommandContext, args: str) -> CommandResult:
    """Cancel the current session's gateway-owned run and drop its queue.

    A registry entry decides "running" (it may outlive the busy state for a
    moment while queued messages are flushed); a busy session without one is
    owned by the task loop / scheduler and cannot be stopped from chat."""
    session_id = ctx.current_session_id
    if not session_id or _SESSION_ID_RE.fullmatch(session_id) is None:
        return CommandResult(text="no session to stop", ok=False)
    runs = ctx.run_registry()
    if not runs.active(session_id):
        meta = _read_meta(ctx.manager.sessions_root / session_id / "meta.json")
        if meta is not None and meta.get("state") in BUSY_STATES:
            return CommandResult(
                text="this run is owned by the task loop/scheduler — not stoppable from chat",
                ok=False,
            )
        return CommandResult(text=f"nothing running in session {session_id}", ok=False)
    dropped = await runs.cancel(session_id, reason=_STOP_REASON)
    if dropped is None:  # the run ended while we looked
        return CommandResult(text=f"nothing running in session {session_id}", ok=False)
    if isinstance(dropped, str):  # FINISHING: settling, nothing was cancelled
        return CommandResult(
            text=f"the run in session {session_id} is already finishing",
            data={"session_id": session_id, "dropped": []},
        )
    lines = [f"stopped the running agent in session {session_id}"]
    if dropped:
        noun = "message" if len(dropped) == 1 else "messages"
        quoted = ", ".join(f'"{_short(text)}"' for text in dropped)
        lines.append(f"dropped {len(dropped)} queued {noun}: {quoted}")
    return CommandResult(
        text="\n".join(lines), data={"session_id": session_id, "dropped": dropped}
    )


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
    registry.register(
        "clear",
        _clear,
        usage="/clear [id|status]",
        # <=100 chars: test_discord_slash pins description == summary
        summary="delete a session by id, all sessions in a status, or the current one",
        params=(
            Param("target", "session id or status (idle, archived, …); empty = current session"),
        ),
    )
    registry.register("status", _status, usage="/status", summary="harness status report")
    registry.register(
        "stop",
        _stop,
        usage="/stop",
        summary="stop the agent running in the current session (drops queued messages)",
        surfaces=frozenset({"web", "discord"}),
        unavailable_hint="run /stop from the web UI or Discord",
    )
    return registry
