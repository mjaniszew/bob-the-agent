"""Dashboard home summary for ``GET /api/overview`` (task 28).

:func:`build_overview` assembles counts (sessions, tasks, scheduled jobs,
skills), the configured agents (names + non-secret settings only), router
ledger counters for today and a small system-usage block. System readings
avoid psutil (the image stays lean): load average (``os.getloadavg``), CPU
count, memory from cgroup v2 (``memory.current`` / ``memory.max``, or
``/proc/meminfo`` when unlimited or missing), the gateway process RSS
(``/proc/self/status``) and disk usage of ``storage.data_dir``. Every
reading is ``None`` when unreadable (macOS dev, missing files) — the route
never fails because of them. The readers take a ``root`` path so tests can
point them at a fake ``/proc`` + cgroup tree.
"""

from __future__ import annotations

import os
import shutil
import time
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from pathlib import Path

from bob_harness import __version__
from bob_harness.commands.status import _BUSY_STATES, _FAILED_STATES
from bob_harness.config import HarnessConfig
from bob_harness.persist import read_jsonl
from bob_harness.skills import SkillsEngine
from bob_harness.tasks import TaskStore

__all__ = [
    "build_overview",
    "build_system",
    "read_disk",
    "read_load",
    "read_memory",
    "read_process_rss",
    "router_today",
    "task_counts",
]

_SYSTEM_ROOT = Path("/")
_SKILL_NAMES_MAX = 12


# ---------------------------------------------------------------------------
# Shared counters (also used by the /materials report)
# ---------------------------------------------------------------------------
def task_counts(task_store: TaskStore) -> dict[str, int]:
    """Per-state counts of picked-up tasks, sorted by state ({} if unreadable)."""
    try:
        states = task_store.list_tasks()
    except OSError:
        states = {}
    counts: dict[str, int] = {}
    for state in states.values():
        if isinstance(state, str):
            counts[state] = counts.get(state, 0) + 1
    return dict(sorted(counts.items()))


def router_today(data_dir: Path) -> tuple[int, int]:
    """``(calls, fallbacks)`` from today's router ledger rows (UTC date)."""
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    try:
        rows = read_jsonl(data_dir / "state" / "router_ledger.jsonl")
    except (OSError, ValueError):
        rows = []
    today_rows = [row for row in rows if str(row.get("ts", "")).startswith(today)]
    return len(today_rows), sum(1 for row in today_rows if row.get("fallback") is True)


# ---------------------------------------------------------------------------
# System readers
# ---------------------------------------------------------------------------
def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _meminfo(root: Path) -> dict[str, int]:
    """``/proc/meminfo`` as bytes per key ({} if unreadable)."""
    values: dict[str, int] = {}
    try:
        text = (root / "proc" / "meminfo").read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        key, _, rest = line.partition(":")
        parts = rest.split()
        if parts and parts[0].isdigit():
            values[key.strip()] = int(parts[0]) * 1024
    return values


def read_memory(root: Path = _SYSTEM_ROOT) -> dict | None:
    """``{"used", "limit"}`` bytes: cgroup v2 first (a ``max`` limit falls
    back to MemTotal), else /proc/meminfo (MemTotal - MemAvailable)."""
    cgroup = root / "sys" / "fs" / "cgroup"
    used = _read_int(cgroup / "memory.current")
    limit = _read_int(cgroup / "memory.max")  # "max" (unlimited) -> None
    meminfo = _meminfo(root)
    total = meminfo.get("MemTotal")
    if limit is None:
        limit = total
    if used is None and total is not None and "MemAvailable" in meminfo:
        used = total - meminfo["MemAvailable"]
    if used is None and limit is None:
        return None
    return {"used": used, "limit": limit}


def read_process_rss(root: Path = _SYSTEM_ROOT) -> int | None:
    """Gateway process resident set size in bytes (``VmRSS``)."""
    try:
        text = (root / "proc" / "self" / "status").read_text(encoding="utf-8")
    except OSError:
        return None
    for line in text.splitlines():
        if line.startswith("VmRSS:"):
            parts = line.split()
            if len(parts) >= 2 and parts[1].isdigit():
                return int(parts[1]) * 1024
    return None


def read_load(
    getloadavg: Callable[[], tuple[float, float, float]] | None = None,
) -> list[float] | None:
    """1/5/15-minute load average, rounded to 2 decimals."""
    try:
        values: Iterable[float] = (getloadavg or os.getloadavg)()
        return [round(float(value), 2) for value in values]
    except (OSError, AttributeError, TypeError, ValueError):
        return None


def read_disk(path: Path) -> dict | None:
    """``{"used", "total"}`` for the filesystem holding ``path`` (the path
    itself is never returned: it must not reach the browser)."""
    try:
        usage = shutil.disk_usage(path)
    except (OSError, ValueError):
        return None
    return {"used": usage.used, "total": usage.total}


def build_system(data_dir: Path, *, root: Path | None = None) -> dict:
    """The ``system`` block. ``root`` is a test seam: the filesystem root the
    /proc + cgroup readers look under (default ``/``); the load average and
    CPU count always come from the live ``os`` calls."""
    root = _SYSTEM_ROOT if root is None else root
    return {
        "load": read_load(),
        "cpus": os.cpu_count(),
        "memory": read_memory(root),
        "process_rss": read_process_rss(root),
        "disk": read_disk(data_dir),
    }


# ---------------------------------------------------------------------------
# Overview
# ---------------------------------------------------------------------------
def _agents(cfg: HarnessConfig) -> list[dict]:
    """Configured agents with non-secret settings only (never ``bin``,
    paths, keys)."""
    agents: list[dict] = []
    for name in type(cfg.agents).model_fields:
        agent_cfg = getattr(cfg.agents, name)
        entry: dict = {
            "name": name,
            "enabled": bool(getattr(agent_cfg, "enabled", True)),
            "default_model": getattr(agent_cfg, "default_model", None),
        }
        for key in ("default_profile", "default_agent"):
            value = getattr(agent_cfg, key, None)
            if isinstance(value, str):
                entry[key] = value
        profiles = getattr(agent_cfg, "profile_timeouts", None)
        if isinstance(profiles, dict):
            entry["profiles"] = sorted(profiles)
        agents.append(entry)
    return agents


def build_overview(
    cfg: HarnessConfig,
    *,
    session_rows: list[dict],
    task_store: TaskStore,
    scheduler_: object | None,
    started_at: float,
) -> dict:
    """The ``GET /api/overview`` body; every key is always present.

    ``session_rows`` are the gateway's meta rows (``state`` key used);
    ``active`` follows ``/status``: busy states that are not failed.
    ``jobs`` is ``None`` when no scheduler is wired.
    """
    data_dir = Path(cfg.storage.data_dir)

    by_state: dict[str, int] = {}
    active = 0
    for row in session_rows:
        state = str(row.get("state") or "")
        by_state[state] = by_state.get(state, 0) + 1
        if state in _BUSY_STATES and state not in _FAILED_STATES:
            active += 1

    tasks = task_counts(task_store)

    jobs: dict | None = None
    if scheduler_ is not None:
        try:
            listed = scheduler_.list_jobs()
        except Exception:  # noqa: BLE001 — the overview degrades, never fails
            listed = []
        by_kind: dict[str, int] = {}
        for job in listed:
            kind = str(job.get("kind"))
            by_kind[kind] = by_kind.get(kind, 0) + 1
        jobs = {"total": len(listed), "by_kind": dict(sorted(by_kind.items()))}

    try:
        skills = SkillsEngine(cfg).list_skills()
    except OSError:
        skills = []

    calls, fallbacks = router_today(data_dir)
    return {
        "version": __version__,
        "uptime_s": round(time.monotonic() - started_at, 1),
        "status": "running",
        "sessions": {
            "total": len(session_rows),
            "by_state": dict(sorted(by_state.items())),
            "active": active,
        },
        "tasks": {"total": sum(tasks.values()), "by_state": tasks},
        "jobs": jobs,
        "skills": {
            "count": len(skills),
            "names": [skill["name"] for skill in skills[:_SKILL_NAMES_MAX]],
        },
        "agents": _agents(cfg),
        "router": {"calls_today": calls, "fallback_today": fallbacks, "model": cfg.router.model},
        "system": build_system(data_dir),
    }
