"""Shared chat-turn dispatch helpers for the web gateway and the Discord bot
(task test-long-running-tasks, Task 10).

Both surfaces route a turn, then either spawn ONE adapter run or a
:class:`~bob_harness.pipelines.PipelineRunner` (which satisfies the same
``AgentRun`` protocol). The decisions live here so the two relay loops stay in
sync:

- :func:`ref_key` — the ``agents_refs`` key of a run: ``"opencode"`` or
  ``"hermes:<profile>"`` (hermes sessions are per profile; a legacy bare
  ``"hermes"`` ref resumes the default profile only — see
  :func:`bob_harness.router.lookup_agent_ref`).
- :func:`pipeline_for` — which pipeline (if any) a routed turn runs: the
  route's own ``pipeline`` field, or a coding follow-up in a session that
  already ran a coding pipeline (a change request whatever the router said,
  or an opencode turn of >= 60 chars that is not a question / report-style
  ask).
- :func:`dispatch` — builds the ``(route, adapter, spec, pipeline)`` for the
  turn; pipeline runs get the raw request as prompt, the session workdir and
  (coding) the session's ``opencode`` ref.
- :func:`status_text` — a pipeline ``[status]`` line carried by a ``system``
  event (adapter system events carry only ``.raw``), else ``None``.
- :func:`relay_status` — bus chunk + log for every status line; transcript
  note for milestones only.
- :func:`remember_ref` — best-effort ``set_agent_ref`` (never fails a run).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from bob_harness.adapters.base import AgentRun, RunSpec, StreamEvent
from bob_harness.bus import Bus
from bob_harness.config import HarnessConfig
from bob_harness.pipelines import (
    STATUS_PREFIX,
    PipelineRunner,
    is_status_tick,
    last_plan_suffix,
    load_pipeline_state,
    results_dir_for,
)
from bob_harness.router import (
    Route,
    agent_ref_key,
    is_change_request,
    is_inquiry,
    lookup_agent_ref,
    resolve_run_profile,
    with_pipeline,
)
from bob_harness.session import Session

__all__ = [
    "Dispatch",
    "dispatch",
    "opencode_workdir",
    "pipeline_for",
    "ref_key",
    "relay_status",
    "remember_ref",
    "route_line",
    "status_text",
]

_LOG = logging.getLogger("bob_harness.gateway")
# A bare opencode route (no change-request match) re-runs the coding pipeline
# only for a request at least this long.
_FOLLOW_UP_MIN_CHARS = 60


@dataclass(frozen=True)
class Dispatch:
    """One turn's run: the (possibly pipeline-forced) route, the adapter or
    pipeline runner, its spec and the pipeline kind (``None`` = single run)."""

    route: Route
    adapter: AgentRun
    spec: RunSpec
    pipeline: str | None


def ref_key(cfg: HarnessConfig, route: Route) -> str:
    """``agents_refs`` key for ``route``'s single run (:func:`agent_ref_key`)."""
    return agent_ref_key(cfg, route.agent, route.profile)


def _runs_of(state: dict, kind: str) -> list[dict]:
    """Runs of ``kind`` (legacy runs without ``kind`` inherit the session kind)."""
    runs = state.get("runs")
    if not isinstance(runs, list):
        return []
    return [r for r in runs if isinstance(r, dict) and r.get("kind", state.get("kind")) == kind]


def opencode_workdir(cfg: HarnessConfig, session_id: str) -> str:
    """Per-session opencode workdir (the adapter validates + mkdir -p's it)."""
    return f"{cfg.agents.opencode.workdir_root}/bob-harness-sessions/{session_id}"


def pipeline_for(cfg: HarnessConfig, session: Session, route: Route, text: str) -> str | None:
    """Pipeline kind for this turn, or ``None`` for a single run (no side effects)."""
    if not cfg.pipelines.enabled:
        return None
    if route.pipeline:
        return route.pipeline
    if not _runs_of(load_pipeline_state(session.session_dir), "coding"):
        return None
    # Follow-up in a coding-pipeline session: a change request (whatever the
    # router said), or a substantial opencode turn that is not a
    # question/report ask (a short "thanks, looks good" stays a single run).
    if is_change_request(text):
        return "coding"
    if (
        route.agent == "opencode"
        and len(text.strip()) >= _FOLLOW_UP_MIN_CHARS
        and not is_inquiry(text)
    ):
        return "coding"
    return None


def route_line(route: Route, pipeline: str | None) -> str:
    line = f"[routed to {route.agent}] {route.task_title}"
    return line + (f" [pipeline {pipeline}]" if pipeline else "")


def dispatch(
    cfg: HarnessConfig,
    session: Session,
    route: Route,
    text: str,
    *,
    resolve_adapter: Callable[[str], AgentRun],
    single_prompt: Callable[[Route], str],
) -> Dispatch:
    """Build the turn's run. ``resolve_adapter`` may raise (the caller's
    honest 503 / ``[run failed]``) — it is called for the run's agent BEFORE
    anything is published. ``single_prompt(route)`` assembles the single-run
    prompt (memory digests + skills + input)."""
    pipeline = pipeline_for(cfg, session, route, text)
    if pipeline is None:
        adapter = resolve_adapter(route.agent)
        spec = RunSpec(
            prompt=single_prompt(route),
            profile=resolve_run_profile(cfg, route.agent, route.profile),
            workdir=opencode_workdir(cfg, session.id) if route.agent == "opencode" else None,
            resume_ref=lookup_agent_ref(cfg, session.agents_refs, route.agent, route.profile),
            timeout_s=getattr(cfg.agents, route.agent).timeout_s,
        )
        return Dispatch(route=route, adapter=adapter, spec=spec, pipeline=None)
    route = with_pipeline(route, pipeline)
    resolve_adapter(route.agent)  # fail honestly before the route line
    state = load_pipeline_state(session.session_dir)
    if pipeline == "coding":
        # Follow-up = the session has a plan-complete coding run (its plan is
        # the one this run builds on); a run that never finished its plan
        # (failed at plan / interrupted / cancelled) leaves nothing to follow.
        prev_plan_suffix = last_plan_suffix(state)
        follow_up = prev_plan_suffix is not None
    else:
        prev_plan_suffix, follow_up = None, bool(_runs_of(state, pipeline))
    runner = PipelineRunner(
        cfg,
        kind=pipeline,
        session_id=session.id,
        session_dir=session.session_dir,
        workdir=opencode_workdir(cfg, session.id),
        results_dir=results_dir_for(cfg, session.id),
        resolve_adapter=resolve_adapter,
        record_ref=session.set_agent_ref,
        follow_up=follow_up,
        prev_plan_suffix=prev_plan_suffix,
    )
    spec = RunSpec(
        prompt=text,
        resume_ref=session.agents_refs.get("opencode") if pipeline == "coding" else None,
    )
    return Dispatch(route=route, adapter=runner, spec=spec, pipeline=pipeline)


def status_text(event: StreamEvent) -> str | None:
    """The ``[status] ...`` text of a pipeline status event, else ``None``."""
    if event.kind == "system" and event.text and event.text.startswith(STATUS_PREFIX):
        return event.text
    return None


async def relay_status(bus: Bus, session: Session, text: str) -> None:
    """Publish a ``[status]`` line as a ``source="status"`` chunk and log it;
    milestones are also persisted as ``system`` transcript notes, periodic
    ticks are not (they would flood the transcript on long runs)."""
    await bus.publish(
        "reply.chunk",
        {"session_id": session.id, "seq": None, "text": text, "source": "status"},
    )
    if not is_status_tick(text):
        await session.append_event("system", {"note": text, "source": "status"})
    _LOG.info("session %s %s", session.id, text)


async def remember_ref(session: Session, key: str, ref: str) -> None:
    """Best-effort ``set_agent_ref`` (ref recording must never fail a run)."""
    if session.agents_refs.get(key) == ref:
        return
    try:
        await session.set_agent_ref(key, ref)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("session %s: agents_ref(%s) recording failed: %s", session.id, key, exc)
