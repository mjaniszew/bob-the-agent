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
Probes run in a worker thread (``asyncio.to_thread``) and only once the stream
has been idle for at least ``tick_s``.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from collections.abc import AsyncIterable, AsyncIterator, Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from bob_harness.adapters.base import StreamEvent

__all__ = [
    "HOST_JUNK_NAMES",
    "STALL_CANCEL_MSG",
    "Tick",
    "is_host_junk",
    "mtime_probe",
    "supervise_stream",
    "tree_probe",
]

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


# Host OS metadata that Finder / Spotlight / Explorer drop into bind mounts.
HOST_JUNK_NAMES = frozenset(
    {".DS_Store", "Thumbs.db", "desktop.ini", ".Spotlight-V100", ".Trashes", ".fseventsd"}
)


def is_host_junk(name: str) -> bool:
    """True for host OS junk entries (incl. AppleDouble ``._*`` files)."""
    return name in HOST_JUNK_NAMES or name.startswith("._")


def tree_probe(
    root: Path | str,
    *,
    prune: Callable[[str], bool] = lambda name: False,
    max_depth: int = 3,
    max_entries: int = 2000,
) -> Callable[[], float | None]:
    """Newest mtime in a bounded walk of ``root`` (opencode workdir liveness).

    Pruned dirs (``node_modules``, dot-dirs ...) are stat-ed but never
    descended into: a new package dir still bumps ``node_modules``' own mtime,
    so a silent ``npm install`` counts as activity while the walk stays cheap.
    Otherwise only FILE mtimes count: host OS junk (``.DS_Store`` & co., see
    :data:`HOST_JUNK_NAMES`) is skipped, and the root / non-pruned dir mtimes
    it would bump are ignored, so Finder on a bind mount never resets the
    stall timer (F2). At most ``max_entries`` entries down to ``max_depth``
    levels are stat-ed. ``None`` when ``root`` is missing or nothing counts.
    """
    base = Path(root)

    def probe() -> float | None:
        newest: float | None = None
        seen = 0
        stack: list[tuple[str, int]] = [(str(base), 0)]
        if not base.is_dir():
            return None
        while stack and seen < max_entries:
            path, depth = stack.pop()
            try:
                entries = os.scandir(path)
            except OSError:
                continue
            with entries:
                for entry in entries:
                    seen += 1
                    if seen > max_entries:
                        break
                    if is_host_junk(entry.name):
                        continue
                    try:
                        mtime = entry.stat(follow_symlinks=False).st_mtime
                        is_dir = entry.is_dir(follow_symlinks=False)
                    except OSError:
                        continue
                    pruned = is_dir and prune(entry.name)
                    if (not is_dir or pruned) and (newest is None or mtime > newest):
                        newest = mtime
                    if is_dir and not pruned and depth + 1 < max_depth:
                        stack.append((entry.path, depth + 1))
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
    # Probes stat the filesystem (tree walks): always off the loop thread.
    last_probe = await asyncio.to_thread(probe) if probe is not None else None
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
            # Probe only once the stream has been quiet for a full tick
            # (skipped while events keep arriving).
            if probe is not None and clock() - last >= tick_s:
                seen = await asyncio.to_thread(probe)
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
            # Reached with the stall cancel already sent when the CONSUMER
            # cancels us while we wait for the stall reap: never cancel the
            # adapter a second time (that would interrupt its SIGTERM ->
            # SIGKILL escalation), just keep waiting for it to finish.
            if not cancel_sent:
                pending.cancel(msg=cancel_msg)
            # Never a second cancel: the reap (kill escalation) runs to the end.
            await _wait_done(pending)
        aclose = getattr(it, "aclose", None)
        if aclose is not None:
            with contextlib.suppress(Exception):
                await aclose()
