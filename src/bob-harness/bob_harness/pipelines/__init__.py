"""Multi-phase pipelines (task test-long-running-tasks).

``PipelineRunner`` runs a deterministic phase list (coding: opencode
plan -> review -> build -> review -> fix; research: hermes simple -> simple ->
researcher) behind the ``AgentRun`` protocol. ``supervise_stream`` wraps one
adapter stream with a stall watchdog and periodic :class:`Tick` heartbeats;
``mtime_probe`` turns file activity (hermes prints nothing until the end of a
run) into a liveness signal.
"""

from bob_harness.pipelines.phases import (
    CODING_PHASES,
    RESEARCH_PHASES,
    PhaseContext,
    PhaseSpec,
    no_issues,
)
from bob_harness.pipelines.runner import (
    STATUS_PREFIX,
    PipelineRunner,
    is_status_tick,
    last_plan_suffix,
    load_pipeline_state,
    mark_running_runs_interrupted,
    results_dir_for,
)
from bob_harness.pipelines.watchdog import Tick, mtime_probe, supervise_stream

__all__ = [
    "CODING_PHASES",
    "RESEARCH_PHASES",
    "STATUS_PREFIX",
    "PhaseContext",
    "PhaseSpec",
    "PipelineRunner",
    "Tick",
    "is_status_tick",
    "last_plan_suffix",
    "load_pipeline_state",
    "mark_running_runs_interrupted",
    "mtime_probe",
    "no_issues",
    "results_dir_for",
    "supervise_stream",
]
