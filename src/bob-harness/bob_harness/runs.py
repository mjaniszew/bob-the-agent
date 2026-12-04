"""In-process registry of live session runs (fix-blocked-sessions).

One :class:`RunRegistry` lives on the shared
:class:`~bob_harness.session_manager.SessionManager` (``manager.runs``), so the
web gateway and the Discord bot see the same entries. An entry tracks one
gateway-owned agent run of a session:

- the asyncio task driving the run (``None`` for a placeholder registered
  before routing finished, or for a continuation waiting for its flush turn);
- agent, pipeline, surface and the start time;
- the last ``[status]`` line;
- a FIFO of user messages queued while the run is busy;
- ``cancel_reason`` (set by ``/stop``) and ``settling`` (set once the run saw
  its first terminal event — a stop then answers ``"finishing"``).

A ``run.json`` snapshot in the session directory lets the out-of-process
terminal CLI read the run status (:func:`read_run_snapshot`). It is written on
register/attach/continue and on milestone status lines only (periodic ticks
update memory only), removed on :meth:`RunRegistry.finish`, and wiped at boot
by :meth:`RunRegistry.clear_stale`. ``mark_settling``, ``cancel``,
``enqueue`` and ``take_queue`` do not rewrite it either, so the on-disk
``queued`` count (and the in-memory-only settling flag) may be stale until the
next milestone; in-process callers use :meth:`RunRegistry.snapshot`. Writing it never raises: an :class:`OSError`
is logged.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from bob_harness.persist import write_json_atomic
from bob_harness.pipelines.runner import is_status_tick

__all__ = [
    "CANCEL_TIMEOUT_S",
    "FINISHING",
    "RUN_FILENAME",
    "RunInfo",
    "RunRegistry",
    "STALE_PENDING_S",
    "read_run_snapshot",
    "unowned_run_snapshot",
]

_LOG = logging.getLogger("bob_harness.runs")

RUN_FILENAME = "run.json"
# Returned by :meth:`RunRegistry.cancel` when the run is already settling.
FINISHING: Literal["finishing"] = "finishing"
# Long enough for adapters' process-group kill (grace_s=5) to complete.
CANCEL_TIMEOUT_S = 15.0
# Backstop: a task-less entry (placeholder / continuation) older than this is
# presumed orphaned (its turn starter died without finishing it); cancel()
# drops it instead of only recording the reason.
# Limitation: age is the only signal. A starter that is merely slow (e.g. a
# router call stuck for > STALE_PENDING_S) is still alive when its entry is
# dropped; when it later reaches attach() there is no entry, so its run is
# untracked (no Stop, no queue, no run.json) — attach() logs a warning and the
# run still settles the session normally.
STALE_PENDING_S = 600.0


def _iso(ts: float) -> str:
    """ISO-8601 seconds + ``Z`` (matches the session transcript clock)."""
    return datetime.fromtimestamp(ts, UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


@dataclass
class RunInfo:
    """One live run of a session (see module docstring)."""

    session_id: str
    task: asyncio.Task[Any] | None
    agent: str | None
    pipeline: str | None
    surface: str | None
    started: float
    last_status: str | None = None
    queue: list[str] = field(default_factory=list)
    cancel_reason: str | None = None
    settling: bool = False


class RunRegistry:
    """Live runs keyed by session id, rooted at the sessions directory."""

    def __init__(self, sessions_root: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._root = Path(sessions_root)
        self._clock = clock
        self._runs: dict[str, RunInfo] = {}

    @property
    def sessions_root(self) -> Path:
        return self._root

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def register(
        self,
        session_id: str,
        task: asyncio.Task[Any] | None,
        *,
        agent: str | None,
        pipeline: str | None,
        surface: str | None,
    ) -> RunInfo:
        """Track a run (replacing any previous entry) and write ``run.json``.

        Replacing an entry whose task is still running is logged as a warning
        (that task is no longer tracked or stoppable)."""
        previous = self._runs.get(session_id)
        if previous is not None and previous.task is not None and not previous.task.done():
            _LOG.warning("runs: register for %s replaces a live run task", session_id)
        info = RunInfo(
            session_id=session_id,
            task=task,
            agent=agent,
            pipeline=pipeline,
            surface=surface,
            started=self._clock(),
        )
        self._runs[session_id] = info
        self._write(info)
        return info

    def register_pending(self, session_id: str, *, surface: str | None) -> RunInfo:
        """Placeholder entry (no task yet) covering the routing window."""
        return self.register(session_id, None, agent=None, pipeline=None, surface=surface)

    def attach(
        self,
        session_id: str,
        task: asyncio.Task[Any],
        *,
        agent: str | None,
        pipeline: str | None,
    ) -> RunInfo | None:
        """Give a placeholder/continuation entry its task; ``None`` (and nothing
        tracked) when the session has no entry — the stale-entry backstop of
        :meth:`cancel` may have dropped the placeholder of a starter that was
        still running (see :data:`STALE_PENDING_S`); that run stays untracked
        and only the warning below records it."""
        info = self._runs.get(session_id)
        if info is None:
            _LOG.warning("runs: attach for %s without an entry (ignored)", session_id)
            return None
        info.task = task
        info.agent = agent
        info.pipeline = pipeline
        self._write(info)
        return info

    def continue_(self, session_id: str) -> None:
        """Keep the entry alive as a continuation for a queued follow-up turn:
        drop the task, clear ``settling`` and ``cancel_reason``. The follow-up
        is a new run, so the start time and last status are reset."""
        info = self._runs.get(session_id)
        if info is None:
            return
        info.task = None
        info.settling = False
        info.cancel_reason = None
        info.started = self._clock()
        info.last_status = None
        self._write(info)

    def finish(self, session_id: str, task: asyncio.Task[Any] | None) -> list[str] | None:
        """Drop the entry owned by ``task`` (``None`` matches an entry without a
        task), delete ``run.json`` and return the leftover queue. A no-op
        returning ``None`` when the entry is missing or owned by another task."""
        info = self._runs.get(session_id)
        if info is None or info.task is not task:
            return None
        del self._runs[session_id]
        try:
            (self._root / session_id / RUN_FILENAME).unlink(missing_ok=True)
        except OSError as exc:
            _LOG.warning("runs: %s/%s not removed: %s", session_id, RUN_FILENAME, exc)
        return info.queue

    def mark_settling(self, session_id: str) -> None:
        """The run saw its first terminal event; a stop now answers
        :data:`FINISHING`."""
        info = self._runs.get(session_id)
        if info is not None:
            info.settling = True

    # ------------------------------------------------------------------
    # Status + queue
    # ------------------------------------------------------------------
    def active(self, session_id: str) -> bool:
        return session_id in self._runs

    def note_status(self, session_id: str, text: str) -> None:
        """Remember the last ``[status]`` line; milestones (not periodic ticks)
        also rewrite ``run.json``."""
        info = self._runs.get(session_id)
        if info is None:
            return
        info.last_status = text
        if not is_status_tick(text):
            self._write(info)

    def enqueue(self, session_id: str, text: str) -> int | None:
        """Queue a user message; return its 1-based position, ``None`` without
        a run."""
        info = self._runs.get(session_id)
        if info is None:
            return None
        info.queue.append(text)
        return len(info.queue)

    def take_queue(self, session_id: str) -> list[str]:
        """Return and clear the queued messages (``[]`` without a run)."""
        info = self._runs.get(session_id)
        if info is None:
            return []
        queued, info.queue = info.queue, []
        return queued

    def cancel_reason(self, session_id: str) -> str | None:
        info = self._runs.get(session_id)
        return info.cancel_reason if info is not None else None

    async def cancel(self, session_id: str, *, reason: str) -> list[str] | str | None:
        """Stop the session's run and drop its queue.

        Returns the dropped messages; :data:`FINISHING` when the run is already
        settling (nothing is cancelled); ``None`` without a run. A placeholder
        (no task) only records ``reason`` for the turn starter to honour —
        unless it is older than :data:`STALE_PENDING_S` (orphaned), in which
        case the entry is dropped (backstop against a leaked entry). A
        real task is cancelled and awaited (up to :data:`CANCEL_TIMEOUT_S`) so
        the adapter's process-group kill completes before the reply.
        """
        info = self._runs.get(session_id)
        if info is None:
            return None
        if info.settling:
            return FINISHING
        info.cancel_reason = reason
        dropped, info.queue = info.queue, []
        task = info.task
        if task is None:
            if self._clock() - info.started > STALE_PENDING_S:
                _LOG.warning("runs: dropping stale task-less entry for %s", session_id)
                self.finish(session_id, None)
            return dropped
        task.cancel()
        if task is not asyncio.current_task():
            await asyncio.wait({task}, timeout=CANCEL_TIMEOUT_S)
        return dropped

    def snapshot(self, session_id: str) -> dict[str, Any] | None:
        info = self._runs.get(session_id)
        return self._snapshot(info) if info is not None else None

    def _snapshot(self, info: RunInfo) -> dict[str, Any]:
        return {
            "agent": info.agent,
            "pipeline": info.pipeline,
            "surface": info.surface,
            "started_at": _iso(info.started),
            "elapsed_s": max(0, int(self._clock() - info.started)),
            "last_status": info.last_status,
            "queued": len(info.queue),
            "owned": True,
        }

    # ------------------------------------------------------------------
    # run.json
    # ------------------------------------------------------------------
    def _write(self, info: RunInfo) -> None:
        directory = self._root / info.session_id
        if not directory.is_dir():
            return  # never create a session dir as a side effect
        try:
            write_json_atomic(directory / RUN_FILENAME, self._snapshot(info))
        except OSError as exc:
            _LOG.warning("runs: %s/%s not written: %s", info.session_id, RUN_FILENAME, exc)

    def clear_stale(self) -> int:
        """Remove every ``*/run.json`` left by a previous process (boot);
        return how many were removed."""
        if not self._root.is_dir():
            return 0
        removed = 0
        for path in self._root.glob(f"*/{RUN_FILENAME}"):
            try:
                path.unlink()
            except OSError as exc:
                _LOG.warning("runs: stale %s not removed: %s", path, exc)
                continue
            removed += 1
        return removed


def unowned_run_snapshot() -> dict[str, Any]:
    """Read-only stand-in for a busy session without a registry entry or
    ``run.json`` — its run belongs to the task loop / scheduler (not
    stoppable, not queueable, start time unknown)."""
    return {
        "agent": None,
        "pipeline": None,
        "surface": None,
        "started_at": None,
        "elapsed_s": None,
        "last_status": None,
        "queued": 0,
        "owned": False,
    }


def read_run_snapshot(
    directory: Path | str, *, clock: Callable[[], float] = time.time
) -> dict[str, Any] | None:
    """The ``run.json`` snapshot of a session directory with ``elapsed_s``
    recomputed from ``started_at``; ``None`` when missing or unreadable."""
    path = Path(directory) / RUN_FILENAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    started_at = data.get("started_at")
    if isinstance(started_at, str):
        try:
            started = datetime.fromisoformat(started_at).timestamp()
        except ValueError:
            pass
        else:
            data["elapsed_s"] = max(0, int(clock() - started))
    return data
