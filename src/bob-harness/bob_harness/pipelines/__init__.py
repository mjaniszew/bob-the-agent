"""Multi-phase pipelines (task test-long-running-tasks).

``supervise_stream`` wraps one adapter stream with a stall watchdog and
periodic :class:`Tick` heartbeats; ``mtime_probe`` turns file activity
(hermes prints nothing until the end of a run) into a liveness signal.
"""

from bob_harness.pipelines.watchdog import Tick, mtime_probe, supervise_stream

__all__ = ["Tick", "mtime_probe", "supervise_stream"]
