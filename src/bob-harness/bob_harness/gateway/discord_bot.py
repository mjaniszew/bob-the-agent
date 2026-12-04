"""Discord bot adapter (ARCHITECTURE.md section 2.8, plan phase R7).

The bot is ONE bus subscription (design 2.8): :meth:`DiscordBot.start` registers
sink ``discord-bot`` and :meth:`DiscordBot._pump` drains its queue, turning
harness traffic into Discord sends. Inbound ``on_message`` mirrors the R6
gateway turn pipeline (:mod:`bob_harness.gateway.app`): allowlist (REVIEW.md R-6)
-> harness commands (:mod:`bob_harness.commands`: ``/new`` ``/status``
``/sessions`` ``/session`` ``/help``; ``/session`` rebinds the channel; the
same commands arrive as slash-command INTERACTIONS via
:mod:`bob_harness.gateway.discord_slash` -> :meth:`DiscordBot.handle_interaction_command`,
answered with followups) ->
``answer T<id> ...`` gate answers (the bus publish IS the contract; the gate
engine wires in at R10) -> chat turn with the same
route line / fallback banner / adapter stream relay / FSM moves.

Parity notes (deliberate, documented):
- ``_run_agent`` is a line-level mirror of the gateway's closure-private relay
  loop with ONE documented deviation: a ``final``/``failed`` StreamEvent
  carrying a truthy ``session_ref`` is recorded via
  ``Session.set_agent_ref`` (the R7 turn loop owns the session; the gateway
  closure does not, but the hermes/opencode adapters emit refs).
- Live runs (fix-blocked-sessions) mirror the gateway: each turn is tracked
  in the shared ``manager.runs`` registry; a message to a running session is
  queued and flushed as the next turn; ``/stop`` cancels the run; a busy
  session without an entry is owned by the task loop/scheduler (refused
  honestly).
- ``_assemble_prompt`` duplicates the gateway helper (memory digests when
  ``route.need_context``, skill bodies for ``route.skill_hints``, input last);
  R12 may extract a shared builder.
- Discord is fire-and-forget (F8): every send/edit failure is logged and
  dropped — the web gateway is unaffected. The pump never crashes.
- Replies to the user carry NO env values and NEVER the bot token (5.3).
- Presentation (:mod:`bob_harness.gateway.discord_format`): Discord shows
  ONLY the user-facing response. While a run streams, one
  ``-# ⏳ working on: <title>`` placeholder stands in for the route line and
  the raw chunks; the final edits it into the response (``meta.response``),
  split on paragraph/line boundaries with balanced code fences. Bus
  payloads, transcripts and the web UI are unchanged.

Client surface (the ONLY client calls bot logic may make — tests inject a
fake with the same six): ``client.user``, ``await send_message(channel,
text)``, ``await edit_message(message, text)``, ``get_channel(id)``,
``await fetch_channel(id)``, ``await create_thread(channel, name)``.
``spawn_bot`` builds the REAL client (``discord.py`` 2.7.1) behind a small
``_RealClient`` wrapper; the heavy ``import discord`` happens inside
``spawn_bot`` only so the module imports lightweight and testable.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime

from bob_harness.adapters import get as registry_get
from bob_harness.adapters.base import RunSpec
from bob_harness.bus import Bus
from bob_harness.commands import (
    CommandContext,
    CommandRegistry,
    CommandResult,
    default_registry,
)
from bob_harness.config import HarnessConfig
from bob_harness.errors import SessionFSMError
from bob_harness.gateway.discord_format import (
    code_block,
    placeholder,
    render_final,
    route_title,
    split_for_discord,
)
from bob_harness.gateway.pipeline_dispatch import (
    dispatch,
    ref_key,
    relay_status,
    remember_ref,
    status_text,
)
from bob_harness.gateway.pipeline_dispatch import (
    route_line as format_route_line,
)
from bob_harness.gateway.reply_format import with_split
from bob_harness.memory import MemoryEngine
from bob_harness.persist import read_jsonl
from bob_harness.pipelines import STATUS_PREFIX, is_status_tick
from bob_harness.router import Route, RouterBrain
from bob_harness.session import ACCEPTS_USER_MESSAGE, BUSY_STATES, Session
from bob_harness.session_manager import SessionManager
from bob_harness.skills import SkillsEngine

__all__ = ["GATE_ANSWER_PATTERN", "HOME_CHANNEL_ENVS", "DiscordBot", "spawn_bot"]

_LOG = logging.getLogger("bob_harness.gateway.discord")

_SINK = "discord-bot"
_TITLE_MAX = 80
_COMMAND_CHUNK_CHARS = 1900  # per-message ceiling for command replies (and /status)
_COMMAND_MAX_PARTS = 3  # command replies never exceed three Discord messages
# successful output of these commands is shown in a ```text code block
_CODE_BLOCK_COMMANDS = frozenset({"sessions", "session", "status", "help"})
_COMMAND_HISTORY_LIMIT = 6  # /session history events shown in Discord
_ROUTE_CHUNK_CHARS = 1900  # chunk_chars fallback mirror == cfg.discord.chunk_chars default
_CHUNK_CHARS_MIN = 200  # cfg.discord.chunk_chars is clamped into [200, 1900]
_CHUNK_CHARS_MAX = 1900
_NOTICE_DROP_LOG_INTERVAL_S = 60.0
_FIRST_CONNECT_GRACE_S = 15.0
_HOME_CHANNEL_ENVS: tuple[str, ...] = ("BOB_HARNESS_DISCORD_HOME_CHANNEL", "DISCORD_HOME_CHANNEL")
GATE_ANSWER_PATTERN: re.Pattern[str] = re.compile(r"^answer\s+T(\S+)\s+(.+)$")
HOME_CHANNEL_ENVS = _HOME_CHANNEL_ENVS
_ALLOWED_STATES = ACCEPTS_USER_MESSAGE  # shared with the web chat gate
# Private pump-queue item (never published on the bus): drop a stale
# session->channel mapping after the run's final was delivered (R7).
_UNMAP_TOPIC = "discord.unmap"
_UNMAP_RETRY_S = 1.0  # pump queue full: retry the unmap item after this delay


Reply = Callable[[str], Awaitable[None]]


class _InteractionAsMessage:
    """Message-shaped view of an interaction for :meth:`DiscordBot.is_allowed`:
    ``author`` = ``interaction.user`` (a guild Member with ``.roles`` or a DM
    User), exactly like ``discord.Message.author`` — one R-6 rule for both."""

    __slots__ = ("author", "channel")

    def __init__(self, interaction: object) -> None:
        self.author = getattr(interaction, "user", None)
        self.channel = getattr(interaction, "channel", None)


class _StreamState:
    """Per-session edit-in-place placeholder (route title + message + timing).
    The raw stream chunks are never shown in Discord. ``sending`` is set while
    the edit round talks to Discord (no longer cancellable: the placeholder
    may already exist); ``send_failed`` stops further placeholder attempts."""

    __slots__ = (
        "edit_task",
        "message",
        "next_edit_at",
        "send_failed",
        "sending",
        "shown",
        "status",
        "title",
    )

    def __init__(self) -> None:
        self.title: str | None = None
        self.status: str | None = None  # latest pipeline milestone (no ticks)
        self.shown: str | None = None
        self.message: object | None = None
        self.next_edit_at: float = 0.0
        self.edit_task: asyncio.Task[None] | None = None
        self.sending: bool = False
        self.send_failed: bool = False


class DiscordBot:
    """The Discord surface of the harness: one inbound message path, one pump.

    ``client`` is the injected six-method shim (real wrapper built by
    :func:`spawn_bot`, fakes in tests). ``brain`` lazily builds the real
    ``RouterBrain`` on first use when not injected; ``adapters`` mirrors the
    gateway seam (None -> registry, mapping/factory verbatim, cached per agent).
    ``clock`` is a zero-arg monotonic-seconds callable (default loop.time).
    """

    def __init__(
        self,
        cfg: HarnessConfig,
        bus: Bus,
        manager: SessionManager,
        *,
        client: object,
        brain: RouterBrain | None = None,
        adapters: Mapping[str, object] | Callable[[str], object] | None = None,
        clock: Callable[[], float] | None = None,
        log: logging.Logger | None = None,
        commands: CommandRegistry | None = None,
    ) -> None:
        self._cfg = cfg
        self._commands = commands if commands is not None else default_registry()
        self._bus = bus
        self._manager = manager
        self._client = client
        self._adapters = adapters
        self._adapter_cache: dict[str, object] = {}
        self._brain = brain
        self._clock = clock if clock is not None else self._loop_time
        self._log = log if log is not None else _LOG
        self._stream: dict[str, _StreamState] = {}
        self._turn_tasks: set[asyncio.Task[None]] = set()
        self._session_channels: dict[str, int] = {}
        self._pump_task: asyncio.Task[None] | None = None
        self._stopping = False
        self._bus_queue: asyncio.Queue[tuple[str, dict]] | None = None
        self._last_notice_drop = float("-inf")

    def _get_brain(self) -> RouterBrain:
        """The injected brain, or the real ``RouterBrain(cfg, bus=bus)`` built on
        first use and cached (production ``spawn_bot`` wiring injects none)."""
        if self._brain is None:
            self._brain = RouterBrain(self._cfg, bus=self._bus)
        return self._brain

    @staticmethod
    def _loop_time() -> float:
        try:
            return asyncio.get_running_loop().time()
        except RuntimeError:  # pragma: no cover — pre-loop bookkeeping only
            return time.monotonic()

    @property
    def commands(self) -> CommandRegistry:
        """The harness command registry this bot dispatches (slash tree source)."""
        return self._commands

    @property
    def turn_tasks(self) -> tuple[asyncio.Task[None], ...]:
        return tuple(self._turn_tasks)

    async def wait_turns(self) -> None:
        """Await all spawned turn tasks, then yield the loop (test convenience).

        Public, documented, test-friendly surface: the pump still needs a few
        scheduling ticks to drain its queue after the last turn task exits.
        """
        while self._turn_tasks:  # a run may spawn a flush turn: drain until quiet
            await asyncio.gather(*list(self._turn_tasks), return_exceptions=False)
            await asyncio.sleep(0)  # let the done callbacks discard finished tasks
        for _ in range(4):
            await asyncio.sleep(0)

    async def start(self) -> None:
        self._bus_queue = self._bus.subscribe(_SINK)
        self._pump_task = asyncio.get_running_loop().create_task(self._pump())
        self._log.info("discord bot listening (home channel: %s)", self._home_channel())

    async def stop(self) -> None:
        self._stopping = True
        tasks: list[asyncio.Task[None]] = []
        if self._pump_task is not None and not self._pump_task.done():
            self._pump_task.cancel()
            tasks.append(self._pump_task)
        for state in list(self._stream.values()):
            if state.edit_task is not None and not state.edit_task.done():
                state.edit_task.cancel()
                tasks.append(state.edit_task)
        tasks.extend(task for task in self._turn_tasks if not task.done())
        for task in tasks:
            task.cancel()
        for task in tasks:
            try:
                await task
            except asyncio.CancelledError:
                pass
        self._bus.unsubscribe(_SINK)

    def allowlist(self) -> tuple[list[str], list[str]]:
        """R-6 allowlist at call time: ``DISCORD_ALLOWED_USERS``/``_ROLES``
        (comma- or space-separated, stripped, empties dropped) win when
        set-and-nonempty, else the config lists; BOTH empty -> allow-all
        (documented PoC single-user default)."""

        def _split(env_name: str) -> list[str] | None:
            raw = os.environ.get(env_name)
            if raw is None or not raw.strip():
                return None
            return [
                token
                for token in (part.strip() for part in raw.replace(",", " ").split())
                if token
            ]

        users = _split("DISCORD_ALLOWED_USERS")
        roles = _split("DISCORD_ALLOWED_ROLES")
        allow = self._cfg.discord.allowlist
        return (
            users if users is not None else [str(item) for item in allow.allow_users],
            roles if roles is not None else [str(item) for item in allow.allow_roles],
        )

    def is_allowed(self, message: object) -> bool:
        """R-6 semantics: other bots always denied; user-id check always runs;
        roles come from ``message.author.roles`` — a guild author is a
        ``discord.Member`` (``discord.Message`` has no ``.member``); a DM
        author is a role-less ``discord.User`` (honest INFO note + denial
        unless the user id matched)."""
        author = getattr(message, "author", None)
        if author is not None and getattr(author, "bot", False):
            return False
        users, roles = self.allowlist()
        if not users and not roles:
            return True
        if str(getattr(author, "id", "")) in users:
            return True
        author_roles = getattr(author, "roles", None)
        if author_roles is not None:
            return any(str(role.id) in roles for role in author_roles)
        if roles:
            self._log.info(
                "role allowlist configured but author has no roles (DM) — user-id allowlist only"
            )
        return False

    # ------------------------------------------------------------------
    # Inbound path (parity with gateway/app.py chat route)
    # ------------------------------------------------------------------
    async def on_message(self, message: object) -> None:
        """One inbound Discord message: ignore-list, allowlist, commands, chat."""
        text = str(getattr(message, "content", "") or "")
        if getattr(message, "author", None) is not None and getattr(message.author, "bot", False):
            return
        identity = self._client_user_id()
        if identity is not None and str(getattr(message.author, "id", "")) == str(identity):
            return
        if not text.strip():
            return
        # Task 22: every inbound message is logged at INFO (before allowlist)
        # so a "online but silent" bot is diagnosable from the harness logs.
        self._log.info(
            "discord inbound: channel=%s user=%s",
            getattr(message.channel, "id", "?"),
            getattr(message.author, "id", "?"),
        )
        if not self.is_allowed(message):
            self._log.info(
                "discord inbound denied by allowlist: channel=%s user=%s",
                getattr(message.channel, "id", "?"),
                getattr(message.author, "id", "?"),
            )
            return
        channel = message.channel
        if self._commands.parse(text) is not None:
            await self._handle_command(message, text)
            return
        match = GATE_ANSWER_PATTERN.match(text.strip())
        if match is not None:
            await self._bus.publish(
                "gate.answered",
                {
                    "task_id": f"T{match.group(1)}",
                    "answer": match.group(2),
                    "channel": str(getattr(channel, "id", "")),
                },
            )
            await self._send(channel, f"✓ answer recorded for T{match.group(1)}")
            return
        await self._handle_chat(message)

    def _client_user_id(self) -> int | str | None:
        identity = getattr(self._client, "user", None)
        return getattr(identity, "id", None) if identity is not None else None

    async def _send(self, channel: object, text: str) -> object | None:
        try:
            return await self._client.send_message(channel, text)
        except Exception as exc:  # noqa: BLE001 — F8: Discord drops never crash the loop
            self._log.warning("discord send failed (%s): %s", getattr(channel, "id", "?"), exc)
            return None

    async def _handle_chat(self, message: object) -> None:
        """One chat message. A session with a live gateway run (a registry
        entry: running, routing placeholder or flush continuation) queues the
        message as the next turn (D1/R2); a busy session without one is owned
        by the task loop/scheduler and is refused (D6). Otherwise a placeholder entry is
        registered (R3) — no await between the busy check and that — and the
        turn starts."""
        text = str(getattr(message, "content", "") or "")
        channel = message.channel
        try:
            session = await self._manager.get_or_create(
                channel_handle=f"discord:{channel.id}"
            )
        except ValueError as exc:
            self._log.warning("discord chat: session resolve failed: %s", exc)
            return
        runs = self._manager.runs
        if runs.active(session.id) or session.state not in _ALLOWED_STATES:
            position = runs.enqueue(session.id, text)
            if position is None:
                await self._send(
                    channel,
                    f"session busy: {session.state} (run owned by the task loop/scheduler)"
                    " — /new to start a fresh conversation",
                )
                return
            try:
                await session.append_event(
                    "user", {"text": text, "source": "discord", "queued": True}
                )
            except OSError as exc:  # the message is queued in memory regardless
                self._log.warning("session %s queued line not written: %s", session.id, exc)
            await self._send(
                channel,
                f"queued ({position}) — runs when the current agent run finishes"
                " · /stop to interrupt",
            )
            return
        runs.register_pending(session.id, surface="discord")
        fresh = self._transcript_length(session) == 0
        try:
            await session.append_event("user", {"text": text, "source": "discord"})
        except BaseException:
            runs.finish(session.id, None)  # any failure drops the placeholder
            raise
        self._session_channels[session.id] = channel.id
        try:
            await self._start_turn(session, text, fresh=fresh)
        except OSError as exc:  # the turn already ended failed (``_abort_turn``)
            self._log.warning("discord chat: storage error for %s: %s", session.id, exc)
            await self._send(channel, f"[run failed] storage error: {exc}")

    async def _start_turn(self, session: Session, text: str, *, fresh: bool = False) -> None:
        """Route + spawn one chat turn for ``text`` (the ``user`` line is
        already on the transcript). The caller holds the session's registry
        entry (placeholder from :meth:`_handle_chat`, or a flush
        continuation); every early exit drops it (``finish(sid, None)``) and
        moves a mid-turn session to ``failed``; a ``/stop`` that landed on it
        before the spawn ends the turn ``failed`` with a stopped final (R3).
        Mirrors the gateway's ``_start_turn``."""
        runs = self._manager.runs
        try:
            if session.state != "routing":
                await self._manager.move(session, "routing")
            pre_len = self._transcript_length(session)
            route = await self._get_brain().route_async(
                text, session=session, session_manager=self._manager
            )
            if self._just_fell_back(session, pre_len):
                await self._bus.publish(
                    "reply.chunk",
                    {
                        "session_id": session.id,
                        "seq": None,
                        "text": "routed by fallback rules",
                        "source": "system",
                    },
                )
            reason = runs.cancel_reason(session.id)
            if reason is not None:
                await self._stop_before_spawn(session, route.agent, reason)
                return
            try:
                # Shared with the web gateway: single run or PipelineRunner
                # (router pipeline field / coding-session follow-up).
                run = dispatch(
                    self._cfg,
                    session,
                    route,
                    text,
                    resolve_adapter=self._resolve_adapter,  # type: ignore[arg-type]
                    single_prompt=lambda r: self._assemble_prompt(session, r, text),
                )
            except Exception as exc:  # noqa: BLE001 — resolve failures are honest 503-parity
                await self._bus.publish(
                    "reply.final",
                    {
                        "session_id": session.id,
                        "text": f"[run failed] no adapter wired for {route.agent} ({exc})",
                        "meta": {"failed": True},
                    },
                )
                await self._abort_turn(session, exc)
                return
            route = run.route
            await self._bus.publish(
                "reply.chunk",
                {
                    "session_id": session.id,
                    "seq": 0,
                    "text": format_route_line(route, run.pipeline),
                    "source": "router",
                },
            )
            router_data = {"agent": route.agent, "task_title": route.task_title}
            if run.pipeline:
                router_data["pipeline"] = run.pipeline
            await session.append_event("router", router_data)
            if (fresh or session.title is None) and route.task_title:
                session.rename(route.task_title[:_TITLE_MAX])
            await self._manager.move(session, "agent_running")
            reason = runs.cancel_reason(session.id)
            if reason is not None:
                await self._stop_before_spawn(session, route.agent, reason)
                return
            self._spawn(
                session,
                route,
                run.spec,
                run.adapter,
                None if run.pipeline else ref_key(self._cfg, route),
                pipeline=run.pipeline,
            )
        except BaseException as exc:
            # Early exit: never leave the session stuck mid-turn (a busy state
            # without an entry reads as "owned by the task loop/scheduler") — except at
            # shutdown (a cancel without a stop reason). Then drop the entry.
            shutdown = (
                isinstance(exc, asyncio.CancelledError)
                and runs.cancel_reason(session.id) is None
            )
            if shutdown:
                runs.finish(session.id, None)
            else:
                await self._abort_turn(session, exc)
            raise

    async def _abort_turn(self, session: Session, exc: BaseException) -> None:
        """Best effort: a mid-turn session moves to ``failed`` (accepts the
        next message); the task-less entry is always dropped."""
        try:
            if session.state in ("routing", "agent_running"):
                try:
                    await self._manager.move(session, "failed")
                except Exception as move_exc:  # noqa: BLE001 — best effort
                    self._log.warning(
                        "session %s not moved to failed after %r: %s", session.id, exc, move_exc
                    )
        finally:
            self._manager.runs.finish(session.id, None)
            self._release_channel(session)

    async def _write_stopped(self, session: Session, agent: str | None, reason: str) -> None:
        """The ``[stopped] <reason>`` final of a run stopped before its task ran."""
        text = f"[stopped] {reason}"
        meta = with_split(
            {"agent": agent, "cost": None, "duration_s": 0.0, "failed": True, "stopped": True},
            text,
        )
        await self._bus.publish(
            "reply.final", {"session_id": session.id, "text": text, "meta": meta}
        )
        await session.append_event("agent_final", {"text": text, "meta": meta})

    async def _stop_before_spawn(self, session: Session, agent: str | None, reason: str) -> None:
        """R3: a ``/stop`` landed on the placeholder entry (routing window):
        no adapter run; the turn ends ``failed`` and the entry is dropped."""
        try:
            await self._write_stopped(session, agent, reason)
            try:
                await self._manager.move(session, "failed")
            except SessionFSMError as exc:
                self._log.warning("session %s stop before spawn: %s", session.id, exc)
        finally:
            self._manager.runs.finish(session.id, None)
            self._release_channel(session)

    def _spawn(
        self,
        session: Session,
        route: Route,
        spec: RunSpec,
        adapter: object,
        key: str | None,
        *,
        pipeline: str | None = None,
    ) -> None:
        """Start the run task and attach it to the session's registry entry."""
        task = asyncio.get_running_loop().create_task(
            self._run_agent(session, route, spec, adapter, key)
        )
        self._track(task)
        task.add_done_callback(lambda done: self._reap_unstarted(session, route, done))
        self._manager.runs.attach(session.id, task, agent=route.agent, pipeline=pipeline)

    def _track(self, task: asyncio.Task[None]) -> None:
        self._turn_tasks.add(task)
        task.add_done_callback(self._turn_tasks.discard)

    def _reap_unstarted(self, session: Session, route: Route, task: asyncio.Task) -> None:
        """Done callback: a task cancelled before its first step never ran
        its ``finally``, so its entry is still attached. Drop it and, for a
        user stop, settle the session ``failed`` with the stopped final."""
        if not task.cancelled():
            return
        reason = self._manager.runs.cancel_reason(session.id)
        if self._manager.runs.finish(session.id, task) is None:
            return  # the run's own finally already settled it
        self._log.warning("session %s run cancelled before it started", session.id)
        if reason is None or self._stopping:
            return
        self._track(
            asyncio.get_running_loop().create_task(
                self._settle_unstarted(session, route, reason)
            )
        )

    async def _settle_unstarted(self, session: Session, route: Route, reason: str) -> None:
        try:
            await self._write_stopped(session, route.agent, reason)
            try:
                await self._manager.move(session, "failed")
            except SessionFSMError as exc:
                self._log.warning("session %s unstarted run not settled: %s", session.id, exc)
        finally:
            self._release_channel(session)

    def _spawn_flush(self, session: Session, text: str) -> None:
        """Run the queued messages as the next turn (their ``user`` lines were
        written at queue time). The continuation entry stays registered, so
        messages arriving meanwhile queue onto it."""

        async def _flush() -> None:
            try:
                await self._start_turn(session, text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — honest terminal, never crash
                self._log.exception("queued turn for session %s not started", session.id)
                final = f"[run failed] queued messages not run: {exc}"
                meta = with_split({"agent": None, "cost": None, "failed": True}, final)
                try:
                    await self._bus.publish(
                        "reply.final", {"session_id": session.id, "text": final, "meta": meta}
                    )
                    await session.append_event("agent_final", {"text": final, "meta": meta})
                except Exception as note_exc:  # noqa: BLE001 — best effort
                    self._log.warning(
                        "session %s flush failure not recorded: %s", session.id, note_exc
                    )

        self._track(asyncio.get_running_loop().create_task(_flush()))

    def _resolve_adapter(self, agent: str) -> object:
        """Gateway adapter seam: cached per agent; mapping/factory/registry."""
        cached = self._adapter_cache.get(agent)
        if cached is not None:
            return cached
        if self._adapters is None:
            adapter = registry_get(agent, self._cfg)
        elif callable(self._adapters):
            adapter = self._adapters(agent)
        else:
            entry = self._adapters.get(agent)
            if entry is None:
                raise KeyError(f"no adapter wired for {agent!r}")
            adapter = entry(agent) if callable(entry) and not hasattr(entry, "run") else entry
        self._adapter_cache[agent] = adapter
        return adapter

    async def _run_agent(
        self,
        session: Session,
        route: Route,
        spec: RunSpec,
        adapter: object,
        key: str | None = None,
    ) -> None:
        """Mirror of the gateway relay loop (chunk/tool/status/final/failed +
        FSM): session refs from any event under ``key`` (``None`` for
        pipelines, which record per-phase refs), ``[status]`` lines relayed as
        ``source="status"`` chunks + ``system`` transcript notes.

        The run is tracked in ``manager.runs`` (attached by :meth:`_spawn`):
        status lines update it; the first final marks it settling; a
        ``/stop`` cancels the task, which closes the adapter stream
        (``aclosing``: the process-group kill runs before the cancel returns)
        and writes ``[stopped] <reason>``. A cancel without a stop reason
        (shutdown) propagates. The ``finally`` settles the run (queue flush)
        and drops a stale channel mapping (R7)."""
        started = time.perf_counter()
        seq = 0
        runs = self._manager.runs

        async def _chunk(event_text: str) -> None:
            nonlocal seq
            seq += 1
            await self._bus.publish(
                "reply.chunk",
                {"session_id": session.id, "seq": seq, "text": event_text, "source": "agent"},
            )
            await session.append_event(
                "agent_chunk", {"seq": seq, "text": event_text, "source": "agent"}
            )

        async def _final(final_text: str, *, failed: bool, stopped: bool = False) -> None:
            runs.mark_settling(session.id)  # before any await: a stop now answers "finishing"
            meta: dict = {
                "agent": route.agent,
                "cost": None,
                "duration_s": round(time.perf_counter() - started, 3),
            }
            if failed:
                meta["failed"] = True
            if stopped:
                meta["stopped"] = True
            # UI improvement 3 parity: persist the same split as a web run
            # (the text sent to Discord stays the full final_text).
            meta = with_split(meta, final_text)
            await self._bus.publish(
                "reply.final", {"session_id": session.id, "text": final_text, "meta": meta}
            )
            await session.append_event("agent_final", {"text": final_text, "meta": meta})

        terminal_seen = False
        shutdown = False
        try:
            stream = adapter.run(spec)  # type: ignore[attr-defined]
            closing = (
                contextlib.aclosing(stream)
                if hasattr(stream, "aclose")
                else contextlib.nullcontext(stream)
            )
            async with closing:
                async for event in stream:
                    if key is not None and event.session_ref:
                        await remember_ref(session, key, event.session_ref)
                    status = status_text(event)
                    if status is not None:
                        await relay_status(self._bus, session, status)
                        runs.note_status(session.id, status)
                        continue
                    if event.kind == "chunk":
                        await _chunk(event.text or "")
                    elif event.kind == "tool":
                        brief = event.tool_brief or event.tool_name or "?"
                        await _chunk(f"[tool] {brief}")
                    elif event.kind == "final":
                        terminal_seen = True
                        await _final(event.final_text or "", failed=False)
                        break
                    elif event.kind == "failed":
                        terminal_seen = True
                        await _final(
                            f"[run failed] {event.error or 'unknown error'}", failed=True
                        )
                        break
                    elif event.kind in ("started", "system"):
                        continue
            if not terminal_seen:
                await _final("[run failed] adapter stream ended without a final event", failed=True)
        except asyncio.CancelledError:
            reason = runs.cancel_reason(session.id)
            if reason is None:
                shutdown = True
                raise  # shutdown: unchanged
            current = asyncio.current_task()
            if current is not None:
                current.uncancel()  # R8: a user stop is handled, not propagated
            await _final(f"[stopped] {reason}", failed=True, stopped=True)
        except Exception as exc:  # noqa: BLE001 — honest terminal, never crash
            self._log.exception("agent run failed for session %s", session.id)
            await _final(f"[run failed] internal error: {exc}", failed=True)
        finally:
            try:
                await self._settle_run(session, shutdown=shutdown)
            finally:
                if not runs.active(session.id):
                    self._release_channel(session)

    async def _post_run_moves(self, session: Session) -> None:
        try:
            await self._manager.move(session, "relaying")
            await self._manager.move(session, "idle")
        except SessionFSMError as exc:
            self._log.warning("session %s post-run moves skipped: %s", session.id, exc)

    async def _settle_run(self, session: Session, *, shutdown: bool) -> None:
        """End of a run (R1/R2/R4), mirroring the gateway: take the queue
        while still busy, move ``relaying`` -> ``idle`` (shielded), take what
        queued meanwhile, then either keep the entry as a continuation and
        start the flush turn (queue non-empty, session idle, no shutdown) or
        drop the entry owned by this task in the innermost ``finally``."""
        runs = self._manager.runs
        task = asyncio.current_task()
        flushing = False
        try:
            queued = runs.take_queue(session.id)
            await asyncio.shield(self._post_run_moves(session))
            queued += runs.take_queue(session.id)
            if queued:
                if shutdown or self._stopping:
                    self._log.info(
                        "session %s: %d queued message(s) dropped at shutdown",
                        session.id, len(queued),
                    )
                elif session.state != "idle":
                    self._log.warning(
                        "session %s ended %s: %d queued message(s) dropped",
                        session.id, session.state, len(queued),
                    )
                    await self._announce_dropped(session, len(queued))
                else:
                    runs.continue_(session.id)
                    flushing = True
                    self._spawn_flush(session, "\n\n".join(queued))
        finally:
            if not flushing:
                runs.finish(session.id, task)

    async def _announce_dropped(self, session: Session, count: int) -> None:
        """Tell the channel (and the transcript) that queued messages were
        dropped because the run did not end cleanly; best effort."""
        note = f"[harness] dropped {count} queued message(s) — the run did not end cleanly"
        try:
            await session.append_event("system", {"note": note})
        except Exception as exc:  # noqa: BLE001 — never break the settle
            self._log.warning("session %s drop note not written: %s", session.id, exc)
        channel_id = self._channel_for(session.id)
        channel = await self._resolve_channel(channel_id) if channel_id is not None else None
        if channel is not None:
            await self._send(channel, note)

    def _release_channel(self, session: Session) -> None:
        """R7: once a run is over, drop ``_session_channels[sid]`` when the
        session is no longer bound to that channel (switched away / ``/new``
        while running). Routed through the bot's own sink queue so the pump
        delivers the run's final (published earlier) before the unmap."""
        channel_id = self._session_channels.get(session.id)
        if channel_id is None or session.channel == f"discord:{channel_id}":
            return
        self._queue_unmap({"session_id": session.id, "channel": channel_id})

    def _queue_unmap(self, payload: Mapping) -> None:
        """Put the unmap item behind the pending finals; a full queue retries
        after :data:`_UNMAP_RETRY_S` (never unmaps ahead of the pump)."""
        if self._bus_queue is None or self._stopping:
            return  # shutting down: a stale entry is harmless
        try:
            self._bus_queue.put_nowait((_UNMAP_TOPIC, payload))
        except asyncio.QueueFull:
            self._log.info("discord pump queue full: unmap of %s deferred", payload)
            asyncio.get_running_loop().call_later(_UNMAP_RETRY_S, self._queue_unmap, payload)

    def _unmap(self, payload: Mapping) -> None:
        session_id = str(payload.get("session_id") or "")
        channel_id = payload.get("channel")
        if self._session_channels.get(session_id) != channel_id:
            return  # remapped meanwhile
        snapshot = self._manager.runs.snapshot(session_id)
        if snapshot is not None and snapshot.get("surface") == "discord":
            return  # a Discord run (e.g. a flush) still streams here
        if self._meta_channel(session_id) == f"discord:{channel_id}":
            return  # bound back to this channel
        self._session_channels.pop(session_id, None)

    def _assemble_prompt(self, session: Session, route: Route, text: str) -> str:
        """Gateway-parity prompt build (deliberate duplication — see module
        docstring): digests when ``route.need_context``, skill bodies for
        ``route.skill_hints``, ``## Input`` always last; enrichment never
        blocks a run."""
        del session
        sections: list[str] = []
        if route.need_context:
            try:
                memory_engine = MemoryEngine(self._cfg, self._bus)
                digests = [memory_engine.digest(name) for name in ("MEMORY", "USER", "lessons")]
                memory = "\n".join(digest for digest in digests if digest)
                if memory:
                    sections.append(f"### Memory digest\n{memory}")
            except Exception as exc:  # noqa: BLE001 — enrichment must never block a run
                self._log.warning("discord prompt: memory digests unavailable: %s", exc)
        if route.skill_hints:
            try:
                skill_engine = SkillsEngine(self._cfg)
                bodies = []
                for name in route.skill_hints:
                    body = skill_engine.get_skill_body(name)
                    if body:
                        bodies.append(f"#### skill: {name}\n{body}")
                if bodies:
                    sections.append("### Skills\n" + "\n\n".join(bodies))
            except Exception as exc:  # noqa: BLE001
                self._log.warning("discord prompt: skill bodies unavailable: %s", exc)
        sections.append(f"## Input\n{text}")
        return "\n\n".join(sections)

    def _transcript_length(self, session: Session) -> int:
        try:
            return len(read_jsonl(session.transcript_path))
        except (OSError, ValueError):
            return 0

    def _just_fell_back(self, session: Session, pre_len: int) -> bool:
        """m4b scan: the R5 fallback banner note appearing after ``pre_len``."""
        try:
            records = read_jsonl(session.transcript_path)[pre_len:]
        except (OSError, ValueError):
            return False
        for record in records:
            if record.get("kind") == "system":
                note = str((record.get("data") or {}).get("note", ""))
                if "routed by fallback" in note:
                    return True
        return False

    def _is_running(self, session: Session) -> bool:
        """A run is in flight: a busy state, or a live registry entry (it may
        outlive the busy state while queued messages are flushed)."""
        return session.state in BUSY_STATES or self._manager.runs.active(session.id)

    def _meta_channel(self, session_id: str) -> str | None:
        """The ``channel`` field of the session's meta.json (None if unreadable)."""
        try:
            meta_path = self._manager.sessions_root / session_id / "meta.json"
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        channel = meta.get("channel") if isinstance(meta, dict) else None
        return channel if isinstance(channel, str) else None

    def _channel_for(self, session_id: str) -> int | None:
        """Discord channel id for a session: the live map first, else the
        session's ``discord:<id>`` meta channel (non-discord channels -> None)."""
        mapped = self._session_channels.get(session_id)
        if mapped is not None:
            return mapped
        channel = self._meta_channel(session_id)
        if channel is not None and channel.startswith("discord:"):
            try:
                return int(channel[len("discord:") :])
            except ValueError:
                return None
        return None

    # ------------------------------------------------------------------
    # /new and /status (m4d)
    # ------------------------------------------------------------------
    async def _handle_new(
        self, channel: object, reply: Reply, *, announce_thread: bool = False
    ) -> bool:
        """/new: archive an idle session (a ``failed`` one is refused), bind
        the new one to a fresh thread (or the same channel when threads are
        unavailable), note the link and acknowledge. A running session is
        left unarchived and keeps streaming into this channel (D5): with a
        thread it also stays bound to this channel (the new session takes
        the thread); without threads the new session takes the channel over
        and the running one only keeps its output mapping. ``reply`` answers
        the invoker (channel send for messages, followup for interactions);
        ``announce_thread`` also tells the invoker where the new thread is
        (interactions)."""
        handle = f"discord:{channel.id}"
        try:
            existing = await self._manager.get_or_create(channel_handle=handle)
        except ValueError as exc:
            self._log.warning("/new: session resolve failed: %s", exc)
            await reply(f"command failed: {exc}")
            return False
        if self._transcript_length(existing) == 0:
            await reply("🆕 conversation started")
            return True
        if self._is_running(existing):
            # D5/R6: leave the running session alone (not archived; its output
            # keeps going to this channel) and open a fresh one explicitly —
            # the channel handle still resolves to the running session.
            self._session_channels[existing.id] = channel.id
            self._log.info("/new while %s is running (%s)", existing.id, existing.state)
            return await self._start_fresh(
                channel,
                reply,
                prior=existing.id,
                announce_thread=announce_thread,
                detach=True,
            )
        if existing.state != "idle":
            refusal = (
                "session failed — /new after it settles or continue chatting to retry"
                if existing.state == "failed"
                else f"busy ({existing.state}) — try again when the run finishes"
            )
            await reply(refusal)
            return False
        try:
            existing.archive()  # sync idle -> archived; appends the state_change line
        except SessionFSMError as exc:
            self._log.warning("/new: archive refused for %s: %s", existing.id, exc)
            await reply(f"command failed: {exc}")
            return False
        self._log.info("/new archived session %s for channel %s", existing.id, handle)
        return await self._start_fresh(
            channel, reply, prior=existing.id, announce_thread=announce_thread
        )

    async def _start_fresh(
        self,
        channel: object,
        reply: Reply,
        *,
        prior: str | None,
        note_key: str = "prior",
        announce_thread: bool = False,
        lead: str | None = None,
        detach: bool = False,
    ) -> bool:
        """Open a fresh session in a new thread (or the same channel when
        threads are unavailable), note the link to ``prior`` under
        ``note_key`` and acknowledge. ``lead`` (e.g. the /clear result line)
        is sent through ``reply`` before the acknowledgement. No state check:
        callers settle that (/new archives, /clear already deleted).
        ``detach`` (R6: the channel's session is still running): create the
        fresh session explicitly and bind the target to it, instead of
        resolving the target handle (which may still name the running
        session)."""
        for part in split_for_discord(lead, _COMMAND_CHUNK_CHARS) if lead else []:
            await reply(part)
        short = datetime.now(UTC).strftime("%H:%M")
        thread = None
        try:
            thread = await self._client.create_thread(channel, f"New chat {short}")
        except Exception as exc:  # noqa: BLE001 — thread failure falls back to the channel
            self._log.warning("thread creation failed (falling back): %s", exc)
            thread = None
        target = thread if thread is not None else channel
        try:
            if detach:
                fresh = await self._manager.get_or_create()
                await self._manager.bind_channel(fresh.id, f"discord:{target.id}")
            else:
                fresh = await self._manager.get_or_create(channel_handle=f"discord:{target.id}")
            await fresh.append_event(
                "note", {"note": "new conversation started", note_key: prior}
            )
        except (ValueError, OSError) as exc:  # honest reply, never an unanswered command
            self._log.warning("fresh session for %s failed: %s", target.id, exc)
            await reply(f"command failed: {exc}")
            return False
        self._session_channels[fresh.id] = target.id
        if thread is None:
            await reply("🆕 conversation started")
            return True
        await self._send(thread, "🆕 conversation started")
        if announce_thread:
            await reply(f"🆕 conversation started in <#{thread.id}>")
        return True

    # ------------------------------------------------------------------
    # Harness command layer (UI2): registry dispatch + intent application
    # ------------------------------------------------------------------
    async def _handle_command(self, message: object, text: str) -> None:
        """A command-shaped MESSAGE: replies go to the message's channel."""
        channel = message.channel

        async def reply(part: str) -> None:
            await self._send(channel, part)

        await self._run_command(channel, text, reply)

    async def _run_command(
        self, channel: object, text: str, reply: Reply, *, interaction: bool = False
    ) -> bool:
        """Dispatch ``text`` through the registry (never routed to an agent),
        apply its intent on ``channel`` and answer through ``reply``. Logs
        ``command /<name> surface=discord ok=<bool>``; returns ``ok``."""
        parsed = self._commands.parse(text)
        name = parsed[0] if parsed else "?"
        ok = False
        try:
            ok = await self._dispatch_and_apply(channel, text, reply, interaction=interaction)
        finally:
            self._log.info("command /%s surface=discord ok=%s", name, ok)
        return ok

    async def _dispatch_and_apply(
        self, channel: object, text: str, reply: Reply, *, interaction: bool
    ) -> bool:
        handle = f"discord:{channel.id}"
        current = self._manager.find_by_channel(handle)
        users, roles = self.allowlist()
        ctx = CommandContext(
            cfg=self._cfg,
            manager=self._manager,
            surface="discord",
            current_session_id=current.id if current is not None else None,
            history_limit=_COMMAND_HISTORY_LIMIT,
            # allow-all (no allowlist) is untrusted: Discord sessions only
            trusted=bool(users or roles),
            runs=self._manager.runs,
        )
        try:
            result = await self._commands.dispatch(text, ctx)
        except Exception as exc:  # noqa: BLE001 — honest error, never crash
            self._log.warning("discord command failed: %s", exc)
            parsed = self._commands.parse(text)
            label = "status unavailable" if parsed and parsed[0] == "status" else "command failed"
            await reply(f"{label}: {exc}")
            return False
        if result is None:  # parse said command-shaped; registry disagreed
            # Command-shaped text is never routed to an agent.
            self._log.warning("discord command not handled by the registry: %.40r", text)
            await reply("command failed: not handled")
            return False
        applied = await self._apply_command(
            channel, result, reply, interaction=interaction, current_id=ctx.current_session_id
        )
        return bool(result.ok and applied)

    async def _apply_command(
        self,
        channel: object,
        result: CommandResult,
        reply: Reply,
        *,
        interaction: bool = False,
        current_id: str | None = None,
    ) -> bool:
        if result.command == "clear":
            for cleared in result.data.get("cleared") or []:
                self._session_channels.pop(cleared, None)
            if result.new_session:
                # The channel's session is gone (deleted or already missing):
                # nothing to archive. ``current_id`` was captured before the
                # dispatch deleted it. Drop the web-oriented second line.
                lead = result.text.split("\n")[0]
                return await self._start_fresh(
                    channel,
                    reply,
                    prior=current_id,
                    note_key="cleared",
                    announce_thread=interaction,
                    lead=lead,
                )
        if result.new_session:
            # unchanged /new flow (archive + thread)
            return await self._handle_new(channel, reply, announce_thread=interaction)
        if result.switch_session and not await self._switch_session(
            channel, result.switch_session, reply
        ):
            return False
        text = result.text
        max_parts = _COMMAND_MAX_PARTS
        if result.command == "status" and result.ok:
            max_parts = 1  # one /status message (capped to _COMMAND_CHUNK_CHARS)
        if result.ok and result.command in _CODE_BLOCK_COMMANDS:
            text = code_block(text)  # aligned columns; errors stay plain
        for part in split_for_discord(text, _COMMAND_CHUNK_CHARS, max_parts=max_parts):
            await reply(part)
        return True

    async def _switch_session(self, channel: object, session_id: str, reply: Reply) -> bool:
        """Rebind this channel to ``session_id`` — also when either side is
        running (D5): a running target is resumed (its history + run status
        are in the command reply); a running current session keeps its
        ``_session_channels`` entry so its remaining output still lands in
        this channel."""
        handle = f"discord:{channel.id}"
        try:
            target = await self._manager.get_or_create(session_id)
        except ValueError as exc:
            await reply(f"cannot resume {session_id}: {exc}")
            return False
        # Resolve the channel's session at bind time: one captured before
        # dispatch may be stale (rebound or /new'd meanwhile).
        current = self._manager.find_by_channel(handle)
        try:
            await self._manager.bind_channel(target.id, handle)
        except ValueError as exc:
            await reply(f"cannot resume {session_id}: {exc}")
            return False
        if (
            current is not None
            and current.id != target.id
            and not self._is_running(current)
        ):
            self._session_channels.pop(current.id, None)
        self._session_channels[target.id] = channel.id
        return True

    # ------------------------------------------------------------------
    # Slash-command INTERACTIONS (UI2b): same command layer, followup replies
    # ------------------------------------------------------------------
    def interaction_allowed(self, interaction: object) -> bool:
        """The R-6 allowlist over an interaction (same rules as messages)."""
        return self.is_allowed(_InteractionAsMessage(interaction))

    async def handle_interaction_command(self, interaction: object, text: str) -> None:
        """Answer an (already deferred) slash-command interaction through the
        harness command layer. Every path ends in at least one followup —
        the interaction is never left unanswered."""
        sent = 0

        async def reply(part: str) -> None:
            nonlocal sent
            sent += 1
            try:
                await interaction.followup.send(part)  # type: ignore[attr-defined]
            except Exception as exc:  # noqa: BLE001 — F8: Discord drops never crash
                self._log.warning("discord interaction followup failed: %s", exc)

        user = getattr(interaction, "user", None)
        channel = getattr(interaction, "channel", None)
        self._log.info(
            "discord interaction: %s channel=%s user=%s",
            (text.split() or ["?"])[0],
            getattr(channel, "id", getattr(interaction, "channel_id", "?")),
            getattr(user, "id", "?"),
        )
        if not self.interaction_allowed(interaction):
            # Defence in depth: the tree callback already refused ephemerally
            # BEFORE deferring. Here the public defer(thinking=True) has
            # happened, so Discord would ignore ephemeral=True — say it plainly.
            self._log.info(
                "discord interaction denied by allowlist: user=%s", getattr(user, "id", "?")
            )
            await reply("not allowed")
            return
        try:
            if channel is None or getattr(channel, "id", None) is None:
                await reply("command failed: no channel for this interaction")
                return
            await self._run_command(channel, text, reply, interaction=True)
        except Exception as exc:  # noqa: BLE001 — honest error, never crash
            self._log.warning("discord interaction command failed: %s", exc)
            await reply(f"command failed: {exc}")
        finally:
            if sent == 0:
                await reply("done")

    # ------------------------------------------------------------------
    # Outbound pump (reply sink) — the bot's ONLY bus subscription
    # ------------------------------------------------------------------
    async def _pump(self) -> None:
        """Drain the ``discord-bot`` sink forever; failures log and continue."""
        queue = self._bus_queue
        assert queue is not None, "pump started before start()"
        while True:
            topic, payload = await queue.get()
            try:
                if topic == "reply.chunk":
                    sid = str(payload.get("session_id") or "")
                    if sid:
                        await self.handle_chunk(
                            sid,
                            str(payload.get("text") or ""),
                            source=payload.get("source"),
                        )
                elif topic == "reply.final":
                    sid = str(payload.get("session_id") or "")
                    meta = payload.get("meta")
                    meta = meta if isinstance(meta, Mapping) else {}
                    if sid:
                        await self.handle_final(
                            sid,
                            str(payload.get("text") or ""),
                            failed=bool(meta.get("failed")),
                            meta=meta,
                        )
                elif topic == _UNMAP_TOPIC:
                    self._unmap(payload)
                elif topic in ("gate.opened", "gate.notify"):
                    await self._notice(f"⏸ task {payload.get('task_id')}: {payload.get('question')}")
                elif topic == "task.state":
                    await self._notice(
                        f"↻ task {payload.get('task_id')}: "
                        f"{payload.get('old')} → {payload.get('new')}"
                    )
                # gate.answered, session.status, user.msg, system.log ... ignored
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 — never crash the pump
                self._log.exception("discord pump error")

    async def handle_chunk(
        self, session_id: str, text: str, *, source: object = None
    ) -> None:
        """One stream chunk: Discord shows a ``-# ⏳ working on: <title>``
        placeholder (title from the router chunk, plus the latest pipeline
        ``[status]`` milestone; ticks are ignored) instead of the raw chunks,
        sent / edited in place through the coalesced edit round."""
        if source == "system":
            return  # "routed by fallback rules" etc.: not shown in Discord
        if source == "status" and is_status_tick(text):
            return  # periodic pipeline ticks never change the placeholder
        channel = self._channel_for(session_id)
        if channel is None:
            return  # a web-only session
        state = self._stream.setdefault(session_id, _StreamState())
        if source in (None, "router"):
            title = route_title(text)
            if title is not None:
                state.title = title
        elif source == "status":
            state.status = text.removeprefix(STATUS_PREFIX)
        if state.send_failed:
            return  # one placeholder attempt per run; the final sends fresh
        if state.shown == placeholder(state.title, state.status):
            return  # nothing new to show
        if state.edit_task is None:
            self._schedule_edit(session_id, channel, state)

    def _schedule_edit(self, session_id: str, channel_id: int, state: _StreamState) -> None:
        delay = max(0.0, state.next_edit_at - self._clock())
        state.edit_task = asyncio.get_running_loop().create_task(
            self._edit_later(session_id, channel_id, delay)
        )

    async def _edit_later(self, session_id: str, channel_id: int, delay: float) -> None:
        """One coalesced edit round: sleep, resolve the channel, send-or-edit."""
        await asyncio.sleep(delay)
        state = self._stream.get(session_id)
        if state is None or self._stopping:
            return
        state.sending = True  # from here on handle_final awaits instead of cancelling
        try:
            if not await self._show_placeholder(session_id, channel_id, state):
                return
        finally:
            state.sending = False
            state.edit_task = None
        state.next_edit_at = self._clock() + (self._cfg.discord.chunk_ms / 1000)
        if (
            not self._stopping
            and self._stream.get(session_id) is state
            and placeholder(state.title, state.status) != state.shown
        ):
            self._schedule_edit(session_id, channel_id, state)  # title changed mid-send

    async def _show_placeholder(
        self, session_id: str, channel_id: int, state: _StreamState
    ) -> bool:
        """Send (first round) or edit the placeholder; False on failure."""
        channel = await self._resolve_channel(channel_id)
        if channel is None:
            self._log.warning("discord stream channel %s vanished for %s", channel_id, session_id)
            self._stream.pop(session_id, None)
            return False
        preview = placeholder(state.title, state.status)
        if state.message is None:
            try:
                state.message = await self._client.send_message(channel, preview)
            except Exception as exc:  # noqa: BLE001 — F8: the web stays unaffected
                self._log.warning("discord stream send failed for %s: %s", session_id, exc)
                state.send_failed = True  # no retry per chunk; the final sends fresh
                return False
        elif preview != state.shown:
            try:
                await self._client.edit_message(state.message, preview)
            except Exception as exc:  # noqa: BLE001 — F8
                self._log.warning("discord stream edit failed for %s: %s", session_id, exc)
                self._stream.pop(session_id, None)
                return False
        state.shown = preview
        return True

    async def _resolve_channel(self, channel_id: int) -> object | None:
        """get_channel-first, fetch-as-fallback; failures -> None (2.8)."""
        channel = self._client.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self._client.fetch_channel(channel_id)
            except Exception as exc:  # noqa: BLE001 — failures -> None
                self._log.debug("fetch_channel(%s) failed: %s", channel_id, exc)
                return None
        return channel

    async def handle_final(
        self,
        session_id: str,
        text: str,
        *,
        failed: bool,
        meta: Mapping | None = None,
    ) -> None:
        """Terminal reply: Discord shows the response only (``meta.response``,
        else the split of ``text``; failed runs as ``⚠️ run failed: …``). The
        placeholder is edited into the first part, the rest is sent in order
        (all parts are sent fresh when that edit fails). A placeholder send
        already in flight is awaited, never cancelled, so it is the message
        edited. Failures are logged only."""
        rendered = render_final(text, {**(meta or {}), **({"failed": True} if failed else {})})
        channel = self._channel_for(session_id)
        if channel is None:
            self._stream.pop(session_id, None)
            return
        state = self._stream.pop(session_id, None)
        task = state.edit_task if state is not None else None
        if task is not None and not task.done():
            if state.sending:  # Discord may already hold the placeholder: wait for it
                try:
                    await asyncio.shield(task)
                except Exception as exc:  # noqa: BLE001 — F8: the final still goes out
                    self._log.warning("discord stream round failed for %s: %s", session_id, exc)
            else:  # still sleeping: nothing sent yet
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        chars = getattr(self._cfg.discord, "chunk_chars", _ROUTE_CHUNK_CHARS) or _ROUTE_CHUNK_CHARS
        chars = max(_CHUNK_CHARS_MIN, min(chars, _CHUNK_CHARS_MAX))
        slices = split_for_discord(rendered, chars) or ["(empty reply)"]
        if state is not None and state.message is not None:
            try:
                await self._client.edit_message(state.message, slices[0])
            except Exception as exc:  # noqa: BLE001 — F8: fall through, send every part
                self._log.warning("discord final edit failed for %s: %s", session_id, exc)
            else:
                slices = slices[1:]
        for piece in slices:
            channel_obj = await self._resolve_channel(channel)
            if channel_obj is None:
                self._log.warning("discord final channel %s vanished for %s", channel, session_id)
                return
            await self._send(channel_obj, piece)

    async def _notice(self, text: str) -> None:
        """Q4 home-channel path for notices with NO originating thread."""
        home = self._home_channel()
        if home is None:
            self._log_notice_drop(text)
            return
        try:
            channel_id = int(str(home))
        except (TypeError, ValueError):
            self._log_notice_drop(text)
            return
        channel = self._client.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self._client.fetch_channel(channel_id)
            except Exception as exc:  # noqa: BLE001 — failures -> None (dropped)
                self._log.debug("fetch_channel(%s) failed: %s", channel_id, exc)
                channel = None
        if channel is None:
            self._log_notice_drop(text)
            return
        await self._send(channel, text)

    def _log_notice_drop(self, text: str) -> None:
        """Rate-limited (60s) honest drop log when no home channel exists."""
        now = self._clock()
        if now - self._last_notice_drop >= _NOTICE_DROP_LOG_INTERVAL_S:
            self._last_notice_drop = now
            self._log.info("notice dropped (no home channel configured): %s", text)

    def _home_channel(self) -> str | None:
        """Q4 resolution: config binding first, then the env scan, else None."""
        configured = self._cfg.discord.home_channel_id
        if configured:
            return str(configured)
        for name in HOME_CHANNEL_ENVS:
            value = os.environ.get(name)
            if value is not None and value.strip():
                return value.strip()
        return None

    # ------------------------------------------------------------------
    # spawn (real client wiring; heavy import lives here only)
    # ------------------------------------------------------------------

async def spawn_bot(
    cfg: HarnessConfig,
    bus: Bus,
    manager: SessionManager,
    *,
    client_factory: Callable[[], object] | None = None,
    brain: RouterBrain | None = None,
    log: logging.Logger | None = None,
) -> DiscordBot | None:
    """Build + start the Discord bot on the RUNNING loop; ``None`` (reason
    logged at INFO "discord bot disabled: ...") when disabled at config level
    or when ``DISCORD_BOT_TOKEN`` is unset/ empty. With ``client_factory`` the
    product is used as the shim client verbatim (test/smoke seam — the real
    ``import discord`` is skipped); otherwise the real discord.py client is
    built here (the ONLY lazy ``import discord`` in the module — module import
    stays lightweight and testable). First-connect failures log ERROR + return
    None (F8: web-only; the PoC does not auto-reconnect — docker restart: unless-stopped restarts
    the whole process). ``brain`` is forwarded to the bot verbatim; when
    omitted the bot lazily builds the real ``RouterBrain``. The token is NEVER logged."""
    _logger = log if log is not None else _LOG
    if not cfg.discord.enabled:
        _logger.info("discord bot disabled: discord.enabled false")
        return None
    token = (os.environ.get("DISCORD_BOT_TOKEN") or "").strip()
    if not token:
        _logger.info("discord bot disabled: DISCORD_BOT_TOKEN unset")
        return None
    if client_factory is not None:
        bot = DiscordBot(
            cfg, bus, manager, client=client_factory(), brain=brain, log=_logger
        )
        await bot.start()
        return bot
    import discord  # lazy: keep module import lightweight + testable (spec rule)

    intents = discord.Intents.default()
    intents.members = True  # privileged; the R-6 role path tolerates its absence
    intents.message_content = True  # REQUIRED (DISCORD_SETUP docs) for on_message text
    inner = discord.Client(intents=intents)
    client = _RealClient(inner)
    bot = DiscordBot(cfg, bus, manager, client=client, brain=brain, log=_logger)

    # UI2b: harness commands as Discord application (slash) commands. The
    # tree attaches to the REAL inner client (discord.py routes INTERACTION
    # events to it); bot logic keeps using the six-method shim.
    slash_sync = None
    try:
        from bob_harness.gateway.discord_slash import SlashSync, build_tree

        tree = build_tree(
            inner,
            bot.commands,
            bot.handle_interaction_command,
            is_allowed=bot.interaction_allowed,
        )
        slash_sync = SlashSync(tree, log=_logger)
    except Exception as exc:  # noqa: BLE001 — slash commands are optional; text commands work
        _logger.error("discord slash commands unavailable: %s", exc)

    first_connect: asyncio.Future[None] = asyncio.get_running_loop().create_future()

    @inner.event
    async def on_ready() -> None:
        if inner.user is not None:
            _logger.info("discord bot connected as %s", inner.user)
        if not first_connect.done():
            first_connect.set_result(None)
        if slash_sync is not None:
            await slash_sync.on_ready()  # once per process; never raises

    @inner.event
    async def on_message(message: object) -> None:
        await bot.on_message(message)

    async def _runner() -> None:
        try:
            await client.start(token)
        except asyncio.CancelledError:
            raise
        except discord.errors.PrivilegedIntentsRequired:
            # Task 22: the generic "connect failed" below names the symptom;
            # this names the fix. The exception still surfaces via first_connect.
            _logger.error(
                "discord bot disabled: privileged intents rejected — enable MESSAGE "
                "CONTENT and SERVER MEMBERS intents for this app in the Discord "
                "developer portal"
            )
            return
        except Exception:  # noqa: BLE001 — surfaced through first_connect below
            return
        finally:
            if not first_connect.done():
                first_connect.set_exception(
                    ConnectionError("discord client exited before on_ready")
                )

    task = asyncio.get_running_loop().create_task(_runner())

    def _runner_done(done: asyncio.Task[None]) -> None:
        if first_connect.done():
            return
        exc = None if done.cancelled() else done.exception()
        first_connect.set_exception(exc or ConnectionError("discord client stopped"))

    task.add_done_callback(_runner_done)
    await bot.start()
    try:
        await asyncio.wait_for(asyncio.shield(first_connect), timeout=_FIRST_CONNECT_GRACE_S)
    except TimeoutError:
        _logger.info("discord gateway connect still pending; continuing web-first")
        first_connect.add_done_callback(
            lambda done: None if done.cancelled() else done.exception()
        )
    except Exception as exc:  # noqa: BLE001 — first-connect failure is honest
        _logger.error("discord bot disabled: connect failed: %s", exc)
        return None
    return bot


class _RealClient:
    """Six-method shim wrapping a real :class:`discord.Client` (design 2.8).

    The whole client surface the bot logic may touch; each method maps one
    line onto discord.py's API (``channel.send`` / ``message.edit`` /
    ``Client.get_channel`` / ``Client.fetch_channel`` / ``create_thread``).
    Failures inside ``fetch_channel`` degrade to ``None`` per the surface
    contract; send/edit failures flow to the caller (the bot logs + drops).
    """

    def __init__(self, inner: object) -> None:
        self._inner = inner

    @property
    def user(self) -> object | None:
        return getattr(self._inner, "user", None)

    async def send_message(self, channel: object, text: str) -> object | None:
        return await channel.send(text)  # type: ignore[attr-defined]

    async def edit_message(self, message: object, text: str) -> object | None:
        return await message.edit(content=text)  # type: ignore[attr-defined]

    def get_channel(self, channel_id: int) -> object | None:
        return self._inner.get_channel(channel_id)  # type: ignore[attr-defined]

    async def fetch_channel(self, channel_id: int) -> object | None:
        try:
            return await self._inner.fetch_channel(channel_id)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — surface contract: failures -> None
            return None

    async def create_thread(self, channel: object, name: str) -> object | None:
        factory = getattr(channel, "create_thread", None)
        if factory is None:  # DMs / unsupported channel types: surface says None
            return None
        try:
            return await factory(name=name)
        except Exception:  # noqa: BLE001 — no-perms: fall back to the plain channel
            return None

    async def start(self, token: str) -> None:
        await self._inner.start(token)  # type: ignore[attr-defined]
