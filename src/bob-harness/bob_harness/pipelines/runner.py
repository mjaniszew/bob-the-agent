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
import json
import logging
import os
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from bob_harness.adapters.base import AgentRun, RunSpec, StreamEvent
from bob_harness.config import HarnessConfig
from bob_harness.persist import AtomicCounter, JsonlWriter
from bob_harness.pipelines.phases import (
    CODING_PHASES,
    RESEARCH_PHASES,
    PhaseContext,
    PhaseSpec,
)
from bob_harness.pipelines.watchdog import Tick, mtime_probe, supervise_stream

__all__ = [
    "PIPELINES_LEDGER",
    "STATE_FILE",
    "STATUS_PREFIX",
    "PipelineRunner",
    "load_pipeline_state",
    "results_dir_for",
]

_LOG = logging.getLogger("bob_harness.pipelines")
STATE_FILE = "pipeline.json"
PIPELINES_LEDGER = Path("state") / "pipelines.jsonl"
STATUS_PREFIX = "[status] "
_SUMMARY_TAIL_CHARS = 4000


def load_pipeline_state(session_dir: Path | str) -> dict:
    """``<session_dir>/pipeline.json`` as a dict (``{}`` when missing/unreadable)."""
    path = Path(session_dir) / STATE_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def results_dir_for(cfg: HarnessConfig, session_id: str, today: date | None = None) -> str:
    """Per-session research results dir: ``<results_root>/<YYYY-MM-DD>/<session_id>``."""
    day = (today or datetime.now(UTC).date()).isoformat()
    return f"{cfg.pipelines.results_root}/{day}/{session_id}"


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
        self._clock = clock
        self._hermes_home = hermes_home or os.environ.get("HERMES_HOME", "/opt/data/hermes")
        self._ledger = JsonlWriter(Path(cfg.storage.data_dir) / PIPELINES_LEDGER)
        self._resume_ref: str | None = None  # coding: the shared opencode session
        self._recorded: dict[str, str] = {}

    # ------------------------------------------------------------------
    # public AgentRun surface
    # ------------------------------------------------------------------
    async def run(self, spec: RunSpec) -> AsyncIterator[StreamEvent]:
        request = spec.prompt
        self._resume_ref = spec.resume_ref if self._kind == "coding" else None
        state = load_pipeline_state(self._session_dir)
        if not isinstance(state.get("runs"), list):
            state = {"runs": []}
        state.update(
            {
                "kind": self._kind,
                "session_id": self._session_id,
                "workdir": self._workdir,
                "results_dir": self._results_dir,
            }
        )
        run_no = len(state["runs"]) + 1
        suffix = "" if run_no == 1 else f"-{run_no}"
        run: dict[str, Any] = {
            "run": run_no,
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
                async for item in self._run_phase(
                    phase, spec, request, outputs, suffix, state, run
                ):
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
            model=spec.model,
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
                date=datetime.now(UTC).date().isoformat(),
                outputs=outputs,
                retry_reason=reason,
                follow_up=self._follow_up,
                suffix=suffix,
                started_at=time.time(),
            )
            if phase.agent == "opencode":
                resume_ref = self._resume_ref  # one shared opencode session per pipeline
            else:
                # hermes: fresh session per phase; a retry resumes only the
                # session its own earlier attempt reported (if any).
                resume_ref = phase_ref if attempt > 1 else None
            pspec = self._phase_spec(phase, spec, phase.render(ctx), resume_ref)
            yield _status(
                f"phase {phase.name} started (agent={phase.agent}, role={phase.role}, "
                f"attempt {attempt})"
            )
            attempt_started = last_status = self._clock()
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
                    if isinstance(item, Tick):
                        now = self._clock()
                        if now - last_status >= pcfg.status_interval_s:
                            last_status = now
                            yield _status(
                                f"{phase.name}: running {_fmt_s(now - attempt_started)}, "
                                f"last activity: {last_tool or 'model thinking'} "
                                f"({int(item.idle_s)}s ago)"
                            )
                        continue
                    if item.session_ref:
                        # Also on ``started``: a stalled attempt's ref is known
                        # before the watchdog kills it, so the retry resumes it.
                        phase_ref = item.session_ref
                        await self._remember_ref(phase, item.session_ref)
                    if item.kind == "chunk":
                        yield item
                    elif item.kind == "tool":
                        last_tool = item.tool_brief or item.tool_name or last_tool
                        yield item
                    elif item.kind == "final":
                        text = item.final_text or ""
                    elif item.kind == "failed":
                        error = item.error or "unknown error"
            finally:
                await stream.aclose()
            duration = self._clock() - phase_started
            ok, why = (False, error) if error else phase.validate(ctx, text)
            if ok:
                artifact = self._write_artifacts(phase, run["run"], suffix, text)
                outputs[phase.name] = text
                self._record(
                    state, run, phase, "done", attempt, duration, phase_ref, artifact, None
                )
                yield _status(f"phase {phase.name} finished in {_fmt_s(duration)}")
                return
            reason = why or "unknown problem"
            if attempt < max_attempts:
                self._record(
                    state, run, phase, "retrying", attempt, duration, phase_ref, None, reason
                )
                retry_ref = self._resume_ref if phase.agent == "opencode" else phase_ref
                via = f" with --session {retry_ref}" if retry_ref else ""
                yield _status(
                    f"stepping in: phase {phase.name} attempt {attempt} failed ({reason}); "
                    f"retrying{via}"
                )
                continue
            self._record(state, run, phase, "failed", attempt, duration, phase_ref, None, reason)
            run["status"], run["finished"] = "failed", _now()
            run["error"] = (
                f"pipeline {self._kind} failed at phase {phase.name} after {attempt} "
                f"attempt(s): {reason}"
            )
            self._save(state)

    def _probe(self, phase: PhaseSpec) -> Callable[[], float | None] | None:
        """Hermes prints nothing until a run ends: its profile files are the
        liveness signal. Opencode streams NDJSON events, so no probe."""
        if phase.agent != "hermes":
            return None
        profile = Path(self._hermes_home) / "profiles" / phase.role
        return mtime_probe([profile, profile / "logs", profile / "sessions"])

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
        AtomicCounter(self._session_dir / STATE_FILE).set(state)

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
