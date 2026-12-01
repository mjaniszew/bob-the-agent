"""PipelineRunner: deterministic multi-phase runs (task test-long-running-tasks D1-D5).

The runner satisfies the :class:`~bob_harness.adapters.base.AgentRun` protocol
(``run(spec)`` -> async iterator of :class:`StreamEvent`), so the gateway
consumes it exactly like an adapter. Every phase runs through
:func:`~bob_harness.pipelines.watchdog.supervise_stream`.

Emitted events:

- ``system`` events whose ``.text`` starts with ``"[status] "``: harness status
  lines (adapters only ever set ``.raw`` on system events, so ``.text`` marks
  harness status);
- relayed ``chunk`` / ``tool`` events of the running phase;
- exactly ONE terminal ``final`` (summary) or ``failed`` event. The terminal
  event carries NO ``session_ref``: agent refs are reported through the
  ``record_ref(key, ref)`` callback (key ``"opencode"`` or ``"hermes:<profile>"``).

Persistence: ``<session_dir>/pipeline.json`` (whole state, atomic rewrite),
``<session_dir>/pipeline/run<n>-<phase>.md`` (each phase's final text), the
phase artifacts inside the project workdir (``docs/PLAN.md`` ...), and one
``<data_dir>/state/pipelines.jsonl`` row per phase outcome.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from bob_harness.adapters.base import AgentRun, RunSpec, StreamEvent
from bob_harness.adapters.hermes import newest_session_id_from_store
from bob_harness.config import HarnessConfig
from bob_harness.persist import AtomicCounter, JsonlWriter
from bob_harness.pipelines.phases import (
    CODING_PHASES,
    RESEARCH_PHASES,
    PhaseContext,
    PhaseSpec,
    clean_agent_text,
    is_pruned_dir,
)
from bob_harness.pipelines.watchdog import Tick, mtime_probe, supervise_stream, tree_probe

__all__ = [
    "PIPELINES_LEDGER",
    "STATE_FILE",
    "STATUS_PREFIX",
    "PipelineRunner",
    "is_status_tick",
    "last_plan_suffix",
    "load_pipeline_state",
    "mark_running_runs_interrupted",
    "results_dir_for",
]

_LOG = logging.getLogger("bob_harness.pipelines")
STATE_FILE = "pipeline.json"
PIPELINES_LEDGER = Path("state") / "pipelines.jsonl"
STATUS_PREFIX = "[status] "
# Periodic progress ticks ("[status] <phase>: running 5m00s, last activity: ...")
# — bus/log only; milestones (phase started/finished/skipped, stepping in,
# pipeline started) are persisted.
_STATUS_TICK_RE = re.compile(r"^\[status\] \S+: running ")
_SUMMARY_TAIL_CHARS = 4000
# An attempt resuming an INHERITED opencode session that fails this fast with
# no output most likely hit a stale/invalid session: retry without --session.
_STALE_REF_WINDOW_S = 30.0
# Coarse kernel clocks vs time.time() (see phases._MTIME_SLACK_S).
_MTIME_SLACK_S = 2.0


def is_status_tick(text: str) -> bool:
    """Whether a status line is a periodic progress tick (not a milestone)."""
    return _STATUS_TICK_RE.match(text or "") is not None


def load_pipeline_state(session_dir: Path | str) -> dict:
    """``<session_dir>/pipeline.json`` as a dict (``{}`` when missing/unreadable;
    a corrupt or non-object file is logged)."""
    path = Path(session_dir) / STATE_FILE
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError as exc:
        _LOG.warning("%s unreadable: %s", path, exc)
        return {}
    try:
        data = json.loads(raw)
    except ValueError as exc:
        _LOG.warning("%s is corrupt (ignored): %s", path, exc)
        return {}
    if not isinstance(data, dict):
        _LOG.warning("%s is not a JSON object (ignored)", path)
        return {}
    return data


def last_plan_suffix(state: dict) -> str | None:
    """Artifact suffix of the session's "plan-complete run" — the LAST coding
    run whose ``plan`` phase finished (``done``), whatever the run's own final
    status — or ``None`` when no coding run finished its plan. A coding turn
    is a follow-up exactly when this is not ``None``; its plan prompt then
    references ``docs/PLAN<suffix>.md``. Legacy runs without ``kind`` inherit
    the session kind."""
    runs = state.get("runs")
    if not isinstance(runs, list):
        return None
    for run in reversed(runs):
        if not isinstance(run, dict) or run.get("kind", state.get("kind")) != "coding":
            continue
        phases = run.get("phases")
        if not isinstance(phases, list):
            continue
        if any(
            isinstance(p, dict) and p.get("name") == "plan" and p.get("status") == "done"
            for p in phases
        ) and isinstance(run.get("run"), int):
            return _suffix(run["run"])
    return None


def _interrupt_running_runs(state: dict) -> int:
    """Mark every run still ``running`` in ``state`` as ``interrupted`` (it was
    cut off by a harness restart / crash); returns how many were marked."""
    runs = state.get("runs")
    if not isinstance(runs, list):
        return 0
    marked = 0
    for run in runs:
        if isinstance(run, dict) and run.get("status") == "running":
            run["status"] = "interrupted"
            marked += 1
    return marked


def mark_running_runs_interrupted(session_dir: Path | str) -> int:
    """Rewrite ``<session_dir>/pipeline.json`` (atomically) with its ``running``
    runs marked ``interrupted``; no write when none is running. Returns the
    number of runs marked. Used by the boot replay for sessions killed
    mid-run. Raises :class:`OSError` when the rewrite fails."""
    state = load_pipeline_state(session_dir)
    marked = _interrupt_running_runs(state)
    if marked:
        state["updated"] = _now()
        AtomicCounter(Path(session_dir) / STATE_FILE).set(state)
    return marked


def results_dir_for(cfg: HarnessConfig, session_id: str, today: date | None = None) -> str:
    """Per-session research results dir: ``<results_root>/<YYYY-MM-DD>/<session_id>``
    (container-local date, matching the ``Today is ...`` the prompts carry)."""
    day = (today or _local_today()).isoformat()
    return f"{cfg.pipelines.results_root}/{day}/{session_id}"


def _local_today() -> date:
    return datetime.now().astimezone().date()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _status(text: str) -> StreamEvent:
    return StreamEvent(kind="system", text=STATUS_PREFIX + text)


def _fmt_s(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    minutes, secs = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m{secs:02d}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h{minutes:02d}m"


def _suffix(run_no: int) -> str:
    return "" if run_no <= 1 else f"-{run_no}"


class PipelineRunner:
    """AgentRun-compatible multi-phase runner (see module docstring)."""

    def __init__(
        self,
        cfg: HarnessConfig,
        *,
        kind: str,
        session_id: str,
        session_dir: Path | str,
        workdir: str | None,
        results_dir: str | None,
        resolve_adapter: Callable[[str], AgentRun],
        record_ref: Callable[[str, str], Awaitable[None]],
        follow_up: bool = False,
        prev_plan_suffix: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        hermes_home: str | None = None,
    ) -> None:
        if kind not in ("coding", "research"):
            raise ValueError(f"unknown pipeline kind {kind!r}")
        self._cfg = cfg
        self._kind = kind
        self._phases: tuple[PhaseSpec, ...] = CODING_PHASES if kind == "coding" else RESEARCH_PHASES
        self._session_id = session_id
        self._session_dir = Path(session_dir)
        self._workdir = workdir
        self._results_dir = results_dir
        self._resolve_adapter = resolve_adapter
        self._record_ref = record_ref
        self._follow_up = follow_up
        # Suffix of the plan-complete run a follow-up builds on (see
        # last_plan_suffix); None -> docs/PLAN.md.
        self._prev_plan_suffix = prev_plan_suffix or ""
        self._clock = clock
        self._hermes_home = hermes_home or os.environ.get("HERMES_HOME", "/opt/data/hermes")
        self._ledger = JsonlWriter(Path(cfg.storage.data_dir) / PIPELINES_LEDGER)
        self._resume_ref: str | None = None  # coding: the shared opencode session
        self._inherited_ref: str | None = None  # opencode ref handed in from a previous run
        self._recorded: dict[str, str] = {}

    # ------------------------------------------------------------------
    # public AgentRun surface
    # ------------------------------------------------------------------
    async def run(self, spec: RunSpec) -> AsyncIterator[StreamEvent]:
        request = spec.prompt
        self._resume_ref = spec.resume_ref if self._kind == "coding" else None
        self._inherited_ref = self._resume_ref
        state = load_pipeline_state(self._session_dir)
        if not isinstance(state.get("runs"), list):
            state = {"runs": []}
        # The session's kind is its FIRST run's kind (a research turn in a
        # coding session must not hide the coding follow-up); runs[].kind
        # records each run's own kind.
        state.setdefault("kind", self._kind)
        state.update(
            {
                "session_id": self._session_id,
                "workdir": self._workdir,
                "results_dir": self._results_dir,
            }
        )
        # A run still "running" here was cut off (harness restart / crash).
        _interrupt_running_runs(state)
        run_no = len(state["runs"]) + 1
        suffix = _suffix(run_no)
        run: dict[str, Any] = {
            "run": run_no,
            "kind": self._kind,
            "request": request[:2000],
            "follow_up": self._follow_up,
            "status": "running",
            "started": _now(),
            "phases": [],
        }
        state["runs"].append(run)
        self._save(state)
        _LOG.info(
            "pipeline %s session %s run %d started (follow_up=%s)",
            self._kind,
            self._session_id,
            run_no,
            self._follow_up,
        )
        outputs: dict[str, str] = {}
        try:
            yield _status(
                f"pipeline {self._kind} run {run_no} started: "
                + " → ".join(f"{p.name}({p.role})" for p in self._phases)
            )
            for phase in self._phases:
                skip_reason = self._skip_reason(phase, outputs)
                if skip_reason is not None:
                    self._record(
                        state, run, phase, "skipped", 0, 0.0, None, None, None, reason=skip_reason
                    )
                    yield _status(f"phase {phase.name} skipped ({skip_reason})")
                    continue
                # aclosing: run().aclose() mid-phase closes the phase stream
                # (and so reaps the child) BEFORE aclose returns.
                async with contextlib.aclosing(
                    self._run_phase(phase, spec, request, outputs, suffix, state, run)
                ) as phase_events:
                    async for item in phase_events:
                        yield item
                if run["status"] == "failed":
                    yield StreamEvent(kind="failed", error=run["error"])
                    return
            run["status"], run["finished"] = "done", _now()
            self._save(state)
            _LOG.info("pipeline %s session %s run %d done", self._kind, self._session_id, run_no)
            yield StreamEvent(kind="final", final_text=self._summary(run, outputs, suffix))
        except (asyncio.CancelledError, GeneratorExit):
            if run["status"] == "running":
                run["status"], run["finished"] = "cancelled", _now()
                self._save(state)
                _LOG.info(
                    "pipeline %s session %s run %d cancelled", self._kind, self._session_id, run_no
                )
            raise
        except Exception as exc:
            if run["status"] == "running":
                run["status"], run["finished"] = "failed", _now()
                run["error"] = f"pipeline {self._kind} internal error: {exc}"
                self._save(state)
            raise

    # ------------------------------------------------------------------
    # phases
    # ------------------------------------------------------------------
    def _skip_reason(self, phase: PhaseSpec, outputs: dict[str, str]) -> str | None:
        if self._follow_up and phase.skip_on_follow_up:
            return "follow-up"  # user decision 2026-12-01: follow-ups skip review_plan
        if phase.skip_if(outputs):
            return "code review reported NO_ISSUES"
        return None

    def _phase_spec(
        self, phase: PhaseSpec, spec: RunSpec, prompt: str, resume_ref: str | None
    ) -> RunSpec:
        opencode = phase.agent == "opencode"
        return RunSpec(
            prompt=prompt,
            agent=phase.role if opencode else None,
            profile=None if opencode else phase.role,
            workdir=self._workdir if opencode else None,
            resume_ref=resume_ref,
            # hermes: never override the per-profile (simple/researcher) models.
            model=spec.model if opencode else None,
            # None -> the adapter's own default (hermes: per-profile timeouts).
            timeout_s=None,
        )

    async def _run_phase(
        self,
        phase: PhaseSpec,
        spec: RunSpec,
        request: str,
        outputs: dict[str, str],
        suffix: str,
        state: dict,
        run: dict,
    ) -> AsyncIterator[StreamEvent]:
        """Run one phase with step-in retries. ``duration_s`` recorded for the
        phase is CUMULATIVE across its attempts (measured from the first)."""
        pcfg = self._cfg.pipelines
        adapter = self._resolve_adapter(phase.agent)
        max_attempts = 1 + pcfg.phase_retries
        tick_s = min(5.0, pcfg.status_interval_s, pcfg.stall_timeout_s / 4)
        phase_started = self._clock()
        phase_ref: str | None = None  # the ref THIS phase's attempts reported
        reason: str | None = None
        for attempt in range(1, max_attempts + 1):
            ctx = PhaseContext(
                request=request,
                workdir=self._workdir,
                results_dir=self._results_dir,
                date=_local_today().isoformat(),
                outputs=outputs,
                retry_reason=reason,
                follow_up=self._follow_up,
                suffix=suffix,
                started_at=time.time(),
                prev_suffix=self._prev_plan_suffix,
            )
            if phase.agent == "opencode":
                resume_ref = self._resume_ref  # one shared opencode session per pipeline
            else:
                # hermes: fresh session per phase; a retry resumes only the
                # session its own earlier attempt reported / left in the store.
                resume_ref = phase_ref if attempt > 1 else None
            pspec = self._phase_spec(phase, spec, phase.render(ctx), resume_ref)
            yield _status(
                f"phase {phase.name} started (agent={phase.agent}, role={phase.role}, "
                f"attempt {attempt})"
            )
            attempt_started = last_status = self._clock()
            attempt_ref: str | None = None
            activity = False  # any chunk/tool event in this attempt
            last_tool: str | None = None
            text = ""
            error: str | None = None
            stream = supervise_stream(
                adapter.run(pspec),
                stall_timeout_s=pcfg.stall_timeout_s,
                tick_s=tick_s,
                probe=self._probe(phase),
                clock=self._clock,
            )
            try:
                async for item in stream:
                    now = self._clock()
                    if now - last_status >= pcfg.status_interval_s:
                        last_status = now
                        idle = item.idle_s if isinstance(item, Tick) else 0.0
                        yield _status(
                            f"{phase.name}: running {_fmt_s(now - attempt_started)}, "
                            f"last activity: {last_tool or 'model thinking'} "
                            f"({int(idle)}s ago)"
                        )
                    if isinstance(item, Tick):
                        continue
                    if item.session_ref:
                        # opencode reports its ref on the early ``started``
                        # event, so a stalled opencode attempt's ref is known
                        # before the watchdog kills it. hermes only reports
                        # it at ``final``; a killed hermes attempt's ref is
                        # recovered from the profile store below.
                        attempt_ref = phase_ref = item.session_ref
                        await self._remember_ref(phase, item.session_ref)
                    if item.kind == "chunk":
                        activity = True
                        yield item
                    elif item.kind == "tool":
                        activity = True
                        last_tool = item.tool_brief or item.tool_name or last_tool
                        yield item
                    elif item.kind == "final":
                        # F4: strip leaked inline reasoning before validation,
                        # artifacts, NO_ISSUES detection and later phases.
                        # F5: prefer the adapter's isolated final answer
                        # (opencode: text after the last tool call) over the
                        # whole narrated transcript; fall back when absent.
                        text = clean_agent_text(item.final_answer) or clean_agent_text(
                            item.final_text
                        )
                    elif item.kind == "failed":
                        error = item.error or "unknown error"
            except Exception as exc:  # noqa: BLE001 — an adapter bug is a failed attempt
                error = str(exc) or type(exc).__name__
                _LOG.warning(
                    "pipeline %s session %s phase %s attempt %d raised: %r",
                    self._kind,
                    self._session_id,
                    phase.name,
                    attempt,
                    exc,
                )
            finally:
                await stream.aclose()
            attempt_s = self._clock() - attempt_started
            duration = self._clock() - phase_started
            if error:
                ok, why = False, error
            else:
                ok, why = await asyncio.to_thread(phase.validate, ctx, text)
            if ok:
                artifact = self._write_artifacts(phase, run["run"], suffix, text)
                outputs[phase.name] = text
                self._record(
                    state, run, phase, "done", attempt, duration, phase_ref, artifact, None
                )
                yield _status(f"phase {phase.name} finished in {_fmt_s(duration)}")
                return
            reason = why or "unknown problem"
            if phase.agent == "hermes" and attempt_ref is None:
                recovered = await self._recover_hermes_ref(phase, ctx.started_at)
                if recovered:
                    phase_ref = recovered
                    await self._remember_ref(phase, recovered)
            if attempt < max_attempts:
                self._record(
                    state, run, phase, "retrying", attempt, duration, phase_ref, None, reason
                )
                dropped = ""
                if (
                    phase.agent == "opencode"
                    and resume_ref is not None
                    and resume_ref == self._inherited_ref
                    and self._resume_ref == resume_ref
                    and not activity
                    and attempt_s < _STALE_REF_WINDOW_S
                ):
                    # The session inherited from a previous run looks stale /
                    # invalid (quick failure, no output): retry without it.
                    _LOG.warning(
                        "pipeline %s session %s phase %s: dropping inherited opencode "
                        "session %s after a quick silent failure",
                        self._kind,
                        self._session_id,
                        phase.name,
                        resume_ref,
                    )
                    self._resume_ref = self._inherited_ref = None
                    dropped = f" (inherited session {resume_ref} looks stale)"
                retry_ref = self._resume_ref if phase.agent == "opencode" else phase_ref
                via = f" with --session {retry_ref}" if retry_ref else " without --session"
                yield _status(
                    f"stepping in: phase {phase.name} attempt {attempt} failed ({reason}); "
                    f"retrying{via}{dropped}"
                )
                continue
            self._record(state, run, phase, "failed", attempt, duration, phase_ref, None, reason)
            run["status"], run["finished"] = "failed", _now()
            run["error"] = (
                f"pipeline {self._kind} failed at phase {phase.name} after {attempt} "
                f"attempt(s): {reason}"
            )
            self._save(state)

    async def _recover_hermes_ref(self, phase: PhaseSpec, since: float) -> str | None:
        """Newest session of the phase's profile started during this attempt
        (hermes prints its session id only at the very end of a run)."""
        profile_dir = Path(self._hermes_home) / "profiles" / phase.role
        try:
            return await asyncio.to_thread(
                newest_session_id_from_store, profile_dir, since - _MTIME_SLACK_S
            )
        except Exception as exc:  # noqa: BLE001 — best effort
            _LOG.warning("hermes session recovery failed: %s", exc)
            return None

    def _probe(self, phase: PhaseSpec) -> Callable[[], float | None] | None:
        """Liveness probes for quiet phases.

        hermes prints nothing until a run ends: its profile files (logs/,
        sessions/, state.db[-wal]) are the signal. The profile is SHARED by
        every hermes run on it, so another concurrent run on the same profile
        can also keep this phase alive (accepted: the run timeout still bounds
        it). opencode streams NDJSON events, but a long silent tool call (e.g.
        ``npm install``) only shows up as workdir file activity: bounded walk,
        pruned dirs stat-ed but never descended into.
        """
        if phase.agent == "hermes":
            profile = Path(self._hermes_home) / "profiles" / phase.role
            return mtime_probe([profile, profile / "logs", profile / "sessions"])
        if self._workdir:
            return tree_probe(self._workdir, prune=is_pruned_dir)
        return None

    async def _remember_ref(self, phase: PhaseSpec, ref: str) -> None:
        if phase.agent == "opencode":
            key = "opencode"
            self._resume_ref = ref
        else:
            key = f"hermes:{phase.role}"
        if self._recorded.get(key) == ref:
            return
        self._recorded[key] = ref
        try:
            await self._record_ref(key, ref)
        except Exception as exc:  # noqa: BLE001 — ref recording must never fail a run
            _LOG.warning(
                "pipeline session %s: record_ref(%s) failed: %s", self._session_id, key, exc
            )

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------
    def _write_artifacts(self, phase: PhaseSpec, run_no: int, suffix: str, text: str) -> str | None:
        artifact: str | None = None
        if phase.artifact and self._workdir:
            artifact = phase.artifact.format(suffix=suffix)
            target = Path(self._workdir) / artifact
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            except OSError as exc:
                _LOG.warning("pipeline artifact %s not written: %s", target, exc)
                artifact = None
        try:
            out = self._session_dir / "pipeline" / f"run{run_no}-{phase.name}.md"
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_text(text, encoding="utf-8")
        except OSError as exc:
            _LOG.warning("pipeline phase transcript not written: %s", exc)
        return artifact

    def _save(self, state: dict) -> None:
        state["updated"] = _now()
        try:
            AtomicCounter(self._session_dir / STATE_FILE).set(state)
        except OSError as exc:  # disk full / volume gone: keep the run going
            _LOG.warning("pipeline state %s not saved: %s", self._session_dir / STATE_FILE, exc)

    def _record(
        self,
        state: dict,
        run: dict,
        phase: PhaseSpec,
        status: str,
        attempt: int,
        duration_s: float,
        session_ref: str | None,
        artifact: str | None,
        error: str | None,
        *,
        reason: str | None = None,
    ) -> None:
        entry = {
            "name": phase.name,
            "agent": phase.agent,
            "role": phase.role,
            "status": status,
            "attempts": attempt,
            "duration_s": round(duration_s, 3),
            "session_ref": session_ref,
            "artifact": artifact,
            "error": error,
            "reason": reason,
        }
        for i, existing in enumerate(run["phases"]):
            if existing.get("name") == phase.name:
                run["phases"][i] = entry
                break
        else:
            run["phases"].append(entry)
        self._save(state)
        try:
            self._ledger.append(
                {
                    "ts": datetime.now(UTC).isoformat(timespec="milliseconds"),
                    "session_id": self._session_id,
                    "pipeline": self._kind,
                    "run": run["run"],
                    "phase": phase.name,
                    "agent": phase.agent,
                    "role": phase.role,
                    "status": status,
                    "attempt": attempt,
                    "duration_s": round(duration_s, 3),
                    "session_ref": session_ref,
                    "artifact": artifact,
                    "error": error,
                    "reason": reason,
                }
            )
        except OSError as exc:
            _LOG.warning("pipelines ledger append failed: %s", exc)
        _LOG.info(
            "pipeline %s session %s run %d phase %s %s (agent=%s role=%s attempt=%d "
            "duration=%.1fs ref=%s artifact=%s%s)",
            self._kind,
            self._session_id,
            run["run"],
            phase.name,
            status,
            phase.agent,
            phase.role,
            attempt,
            duration_s,
            session_ref,
            artifact,
            f" error={error}" if error else "",
        )

    def _summary(self, run: dict, outputs: dict[str, str], suffix: str) -> str:
        lines = [f"Pipeline {self._kind} run {run['run']} finished."]
        lines.append("")
        lines.append("Phases:")
        for p in run["phases"]:
            extra = f" ({p['reason']})" if p.get("reason") else ""
            lines.append(
                f"- {p['name']} [{p['role']}]: {p['status']}{extra}, "
                f"{_fmt_s(p['duration_s'])}, attempts {p['attempts']}"
            )
        lines.append("")
        lines.append("Artifacts:")
        if self._kind == "coding":
            lines.append(f"- project: {self._workdir}")
            for p in run["phases"]:
                if p.get("artifact"):
                    lines.append(f"- {p['artifact']}")
        else:
            base = Path(self._results_dir or "")
            lines.append(f"- report: {base / 'report.md'}")
            lines.append(
                f"- materials: {base / 'materials-news.md'}, {base / 'materials-markets.md'}"
            )
        last = next((outputs[p.name] for p in reversed(self._phases) if p.name in outputs), "")
        if last:
            lines.append("")
            lines.append("Last phase output:")
            lines.append(last[-_SUMMARY_TAIL_CHARS:])
        return "\n".join(lines)
