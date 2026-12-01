"""Shared chat-turn dispatch helpers for the web gateway and the Discord bot
(task test-long-running-tasks, Task 10).

Both surfaces route a turn, then either spawn ONE adapter run or a
:class:`~bob_harness.pipelines.PipelineRunner` (which satisfies the same
``AgentRun`` protocol). The decisions live here so the two relay loops stay in
sync:

- :func:`ref_key` — the ``agents_refs`` key of a run: ``"opencode"`` or
  ``"hermes:<profile>"`` (hermes sessions are per profile; legacy bare
  ``"hermes"`` keys are deliberately ignored because their profile is unknown).
- :func:`pipeline_for` — which pipeline (if any) a routed turn runs: the
  route's own ``pipeline`` field, or a coding follow-up in a session that
  already ran a coding pipeline (router said opencode, or the text reads like
  a change request even though the router said hermes).
- :func:`dispatch` — builds the ``(route, adapter, spec, pipeline)`` for the
  turn; pipeline runs get the raw request as prompt, the session workdir and
  (coding) the session's ``opencode`` ref.
- :func:`status_text` — a pipeline ``[status]`` line carried by a ``system``
  event (adapter system events carry only ``.raw``), else ``None``.
- :func:`remember_ref` — best-effort ``set_agent_ref`` (never fails a run).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from bob_harness.adapters.base import AgentRun, RunSpec, StreamEvent
from bob_harness.config import HarnessConfig
from bob_harness.pipelines import (
    STATUS_PREFIX,
    PipelineRunner,
    load_pipeline_state,
    results_dir_for,
)
from bob_harness.router import Route, is_change_request, resolve_run_profile, with_pipeline
from bob_harness.session import Session

__all__ = [
    "Dispatch",
    "dispatch",
    "opencode_workdir",
    "pipeline_for",
    "ref_key",
    "remember_ref",
    "route_line",
    "status_text",
]

_LOG = logging.getLogger("bob_harness.gateway")


@dataclass(frozen=True)
class Dispatch:
    """One turn's run: the (possibly pipeline-forced) route, the adapter or
    pipeline runner, its spec and the pipeline kind (``None`` = single run)."""

    route: Route
    adapter: AgentRun
    spec: RunSpec
    pipeline: str | None


def ref_key(cfg: HarnessConfig, route: Route) -> str:
    """``agents_refs`` key for ``route``'s single run."""
    if route.agent == "hermes":
        return f"hermes:{resolve_run_profile(cfg, route.agent, route.profile)}"
    return route.agent


def opencode_workdir(cfg: HarnessConfig, session_id: str) -> str:
    """Per-session opencode workdir (the adapter validates + mkdir -p's it)."""
    return f"{cfg.agents.opencode.workdir_root}/bob-harness-sessions/{session_id}"


def pipeline_for(cfg: HarnessConfig, session: Session, route: Route, text: str) -> str | None:
    """Pipeline kind for this turn, or ``None`` for a single run (no side effects)."""
    if not cfg.pipelines.enabled:
        return None
    if route.pipeline:
        return route.pipeline
    if load_pipeline_state(session.session_dir).get("kind") == "coding" and (
        route.agent == "opencode" or is_change_request(text)
    ):
        return "coding"  # follow-up in a coding-pipeline session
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
            resume_ref=session.agents_refs.get(ref_key(cfg, route)),
            timeout_s=getattr(cfg.agents, route.agent).timeout_s,
        )
        return Dispatch(route=route, adapter=adapter, spec=spec, pipeline=None)
    route = with_pipeline(route, pipeline)
    resolve_adapter(route.agent)  # fail honestly before the route line
    state = load_pipeline_state(session.session_dir)

    async def _record(key: str, ref: str) -> None:
        await session.set_agent_ref(key, ref)

    runner = PipelineRunner(
        cfg,
        kind=pipeline,
        session_id=session.id,
        session_dir=session.session_dir,
        workdir=opencode_workdir(cfg, session.id),
        results_dir=results_dir_for(cfg, session.id),
        resolve_adapter=resolve_adapter,
        record_ref=_record,
        follow_up=bool(state.get("runs")),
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


async def remember_ref(session: Session, key: str, ref: str) -> None:
    """Best-effort ``set_agent_ref`` (ref recording must never fail a run)."""
    if session.agents_refs.get(key) == ref:
        return
    try:
        await session.set_agent_ref(key, ref)
    except Exception as exc:  # noqa: BLE001
        _LOG.warning("session %s: agents_ref(%s) recording failed: %s", session.id, key, exc)
