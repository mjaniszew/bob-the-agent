"""Stall watchdog around an adapter stream (task test-long-running-tasks D3/D4).

``asyncio.wait`` (NOT ``wait_for``) polls the pending ``__anext__`` every
``tick_s`` so the adapter generator is never cancelled by a tick. Only a real
stall cancels it, exactly ONCE and with ``msg="stall"``: the adapter sees
``CancelledError("stall")`` at its current await, its own ``finally`` killpg's
the child (SIGTERM, grace, SIGKILL) and the ledger row reads
``cancelled by harness: stall``. The watchdog then waits for that reap to
finish without cancelling again, so the SIGTERM -> SIGKILL escalation is never
interrupted, and only afterwards yields the terminal ``failed`` event.

Liveness = any event from the stream, or (optional ``probe``) a change of the
newest mtime it reports. Hermes prints nothing until a run ends, so hermes
phases pass a probe over the profile's logs / sessions / state.db files.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from bob_harness.adapters.base import StreamEvent

__all__ = ["STALL_CANCEL_MSG", "Tick", "mtime_probe", "supervise_stream"]

STALL_CANCEL_MSG = "stall"


@dataclass(frozen=True)
class Tick:
    """Heartbeat yielded every ``tick_s`` while the stream is quiet."""

    idle_s: float  # seconds since the last child event / probe activity


def mtime_probe(paths: Iterable[Path | str]) -> Callable[[], float | None]:
    """Newest mtime of the given files / of the given dirs and their direct
    children. Missing paths are ignored; ``None`` when nothing exists."""
    roots = [Path(p) for p in paths]

    def probe() -> float | None:
        newest: float | None = None
        for root in roots:
            candidates: list[Path] = [root]
            if root.is_dir():
                with contextlib.suppress(OSError):
                    candidates.extend(root.iterdir())
            for candidate in candidates:
                try:
                    mtime = candidate.stat().st_mtime
                except OSError:
                    continue
                if newest is None or mtime > newest:
                    newest = mtime
        return newest

    return probe


async def _wait_done(fut: asyncio.Future) -> None:
    """Wait until ``fut`` finished WITHOUT cancelling it (``asyncio.wait``
    never cancels the awaited future, even when the waiter is cancelled), and
    retrieve its outcome so no 'exception never retrieved' warning fires."""
    if not fut.done():
        await asyncio.wait({fut})
    if not fut.cancelled():
        fut.exception()


async def supervise_stream(
    stream: AsyncIterable[StreamEvent],
    *,
    stall_timeout_s: float,
    tick_s: float,
    probe: Callable[[], float | None] | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AsyncIterator[StreamEvent | Tick]:
    """Relay ``stream`` events, yield :class:`Tick` heartbeats while it is
    quiet, and end with a ``failed`` event after ``stall_timeout_s`` of no
    activity (the stream is cancelled once with ``msg="stall"`` and reaped)."""
    it = stream.__aiter__()
    last = clock()
    last_probe = probe() if probe is not None else None
    pending: asyncio.Future | None = None
    cancel_sent = False
    cancel_msg: str | None = None
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(it.__anext__())
            done, _ = await asyncio.wait({pending}, timeout=tick_s)
            if pending in done:
                fut, pending = pending, None
                try:
                    event = fut.result()
                except StopAsyncIteration:
                    return
                last = clock()
                yield event
                continue
            if probe is not None:
                seen = probe()
                if seen is not None and seen != last_probe:
                    last_probe, last = seen, clock()
            idle = clock() - last
            if idle >= stall_timeout_s:
                break
            yield Tick(idle_s=idle)
        # Stall: cancel ONCE with the reason, then wait for the adapter's own
        # finally (killpg SIGTERM -> SIGKILL + ledger row) to complete.
        cancel_sent = True
        pending.cancel(msg=STALL_CANCEL_MSG)
        await _wait_done(pending)
        pending = None
        yield StreamEvent(
            kind="failed",
            error=f"stalled: no agent activity for {int(idle)}s (watchdog)",
        )
    except asyncio.CancelledError as exc:
        # Consumer cancel: forward its reason (if any) to the adapter.
        cancel_msg = str(exc.args[0]) if exc.args and exc.args[0] else None
        raise
    finally:
        if pending is not None and not pending.done():
            if not cancel_sent:
                pending.cancel(msg=cancel_msg)
            # Never a second cancel: the reap (kill escalation) runs to the end.
            await _wait_done(pending)
        aclose = getattr(it, "aclose", None)
        if aclose is not None:
            with contextlib.suppress(Exception):
                await aclose()
