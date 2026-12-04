"""Disk-built harness status report (``/status`` on every surface).

Logic moved verbatim from the former ``DiscordBot._build_status``; Discord's
``/status`` now comes from this function via the command registry and keeps
its own 1900-char cap at the call site.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from bob_harness.config import HarnessConfig

__all__ = ["build_status", "run_line"]

_BUSY_STATES = frozenset({"created", "routing", "agent_running", "relaying", "agent_failed"})
_FAILED_STATES = frozenset({"failed", "agent_failed"})
_TERMINAL_TASK_STATES = frozenset({"done", "failed", "cancelled", "skipped", "archived"})


def build_status(cfg: HarnessConfig) -> str:
    """One-line status: session counts, task inbox/active, scheduled jobs.
    Read-only over ``storage.data_dir``; unreadable entries are skipped."""
    data_dir = Path(cfg.storage.data_dir)
    total = busy = idle_count = failed = 0
    root = data_dir / "sessions"
    if root.is_dir():
        for directory in sorted(root.iterdir()):
            if not directory.is_dir():
                continue
            try:
                meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            total += 1
            state = str(meta.get("state") or "")
            if state == "idle":
                idle_count += 1
            elif state in _FAILED_STATES:
                failed += 1
            elif state in _BUSY_STATES:
                busy += 1
    inbox = 0
    active = 0
    tasks_root = data_dir / "tasks"
    inbox_root = tasks_root / "inbox"
    if inbox_root.is_dir():
        inbox = sum(1 for entry in inbox_root.iterdir() if entry.is_dir())
    if tasks_root.is_dir():
        for directory in sorted(tasks_root.iterdir()):
            if not directory.is_dir():
                continue
            state_path = directory / "state.json"
            try:
                parsed = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            state = str(parsed.get("state") or "")
            if state and state not in _TERMINAL_TASK_STATES:
                active += 1
    scheduled = 0
    next_job = "—"
    scheduler_path = data_dir / "state" / "scheduler.json"
    if scheduler_path.is_file():
        try:
            parsed = json.loads(scheduler_path.read_text(encoding="utf-8"))
            jobs = parsed.get("jobs") if isinstance(parsed, dict) else None
            rows = [row for row in jobs if isinstance(row, dict)] if isinstance(jobs, list) else []
            scheduled = len(rows)
            next_job = next(
                (
                    str(row.get("id") or row.get("job_id"))
                    for row in sorted(rows, key=lambda row: str(row.get("at") or ""))
                    if str(row.get("id") or row.get("job_id") or "").strip()
                ),
                "—",
            )
        except (OSError, ValueError):
            return (
                f"harness status — sessions: {total} (busy: {busy}, idle: {idle_count}, "
                f"failed: {failed}) · tasks: inbox {inbox}, active {active} · "
                "scheduled jobs: 0 (no scheduler state)"
            )
    return (
        f"harness status — sessions: {total} (busy: {busy}, idle: {idle_count}, "
        f"failed: {failed}) · tasks: inbox {inbox}, active {active} · "
        f"scheduled jobs: {scheduled} (next: {next_job})"
    )


def _human(seconds: object) -> str:
    """``45s``, ``4m``, ``1h12m`` (coarse: a chat status line)."""
    try:
        total = max(0, int(seconds))  # type: ignore[call-overload]
    except (TypeError, ValueError):
        total = 0
    if total < 60:
        return f"{total}s"
    minutes = total // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m" if minutes else f"{hours}h"


def run_line(snapshot: dict[str, Any]) -> str:
    """One line describing a live run snapshot (``RunRegistry.snapshot`` or
    ``run.json``): ``agent running: <agent>[ (pipeline <p>)] for <elapsed>``
    plus `` · last: <status>`` and `` · <n> queued`` when present. A
    placeholder entry (no agent yet) renders as ``routing…``; a run owned by
    the task loop / scheduler (``owned: false``) as ``agent running (task
    loop/scheduler)``, and a snapshot without ``elapsed_s`` has no duration."""
    if snapshot.get("owned") is False:  # task loop / scheduler: no details
        return "agent running (task loop/scheduler)"
    agent = snapshot.get("agent")
    pipeline = snapshot.get("pipeline")
    what = str(agent) if agent else "routing…"
    if agent and pipeline:
        what += f" (pipeline {pipeline})"
    line = f"agent running: {what}"
    elapsed = snapshot.get("elapsed_s")
    if elapsed is not None:  # unknown start time: no duration
        line += f" for {_human(elapsed)}"
    last = snapshot.get("last_status")
    if last:
        line += f" · last: {last}"
    queued = snapshot.get("queued")
    if isinstance(queued, int) and queued > 0:
        line += f" · {queued} queued"
    return line
