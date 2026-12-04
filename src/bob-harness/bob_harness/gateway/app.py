"""Harness HTTP gateway: the FastAPI app factory (ARCHITECTURE.md sections
2.7, 5.2, 5.3 and 7.2; DECISIONS.md D6/D8; plan phase R6).

:func:`create_app(cfg, bus, manager, *, router_brain=None, adapters=None,
test_limiter=None, taskloop_=None, scheduler_=None, commands_=None, spa_dir=None)` wires:

- **Auth (D6/5.2, task 25)** — ``X-API-Key`` (``hmac.compare_digest``
  against ``cfg.api_key``; ``401`` + ``WWW-Authenticate: APIKey``) OR a
  ``bob_harness_session`` HttpOnly cookie issued by ``POST /api/login``. The
  browser logs in on ``GET /login`` with the username/password from
  ``BOB_HARNESS_UI_USERNAME`` / ``BOB_HARNESS_UI_PASSWORD`` (automation may
  still send ``{"api_key": ...}``); the public ``GET /api/login/status``
  says whether that login is configured. The cookie is an opaque random token
  (``secrets.token_urlsafe(32)``) with no relation to any secret; the server
  keeps only ``sha256(token)`` in ``<data_dir>/state/ui_sessions.json``
  (:class:`~bob_harness.gateway.ui_sessions.UiSessionStore`), scoped by a
  server-side credential fingerprint so a credential change drops every
  session. ``POST /api/logout`` revokes the token. The password is only
  ever compared (constant time) and never echoed, logged or sent anywhere.
  The SPA routes (``/``, ``/chat``, ``/tasks``, ``/jobs``, ``/skills``)
  redirect unauthenticated callers to ``/login`` (303).
- **404-not-403 (5.3)** — every id-bearing route validates the id against the
  generic ``^[a-zA-Z0-9-_]{1,64}$`` guard (a superset of the 8-char base32
  alphabet) BEFORE any lookup; guard misses and unknown sessions both return
  404 (no existence oracle, no traversal).
- **Rate limits (5.2/5.3)** — slowapi with in-memory storage keyed by remote
  address: ``cfg.rate_limit.per_minute``/minute on the writes (chat/login/
  handoff), ``cfg.rate_limit.stream_per_minute``/minute on the SSE stream.
- **Web UI (task 28)** — the React SPA built into ``gateway/static/app``
  (:mod:`bob_harness.gateway.spa`): the same ``index.html`` for every SPA
  route and ``/login`` (``no-store``), public hashed ``/assets/*``; ``503``
  with a build hint when the bundle is missing. Every API answers JSON only.
- **Routes** — see the section 2.7 table (repo-adjusted names): healthz, SPA
  pages + assets, chat turn, SSE stream, session meta list, transcript
  tail, materials report (7.2: sizes/counts/names only — NEVER file contents,
  env values, or raw ledger rows), task list/detail meta routes + the
   WAITING_INPUT gate answer write (2.11/D18; repo-adjusted answer path) and
   the internal handoff proxy. R11 adds the ``/api/schedule`` list, create
   and delete routes over the wired scheduler engine; task 28 adds the
   read-only dashboard routes ``/api/overview``, ``/api/skills`` and
   ``/api/schedule/{job_id}``.

- **Streaming contract** — the bus is NOT replayable: an SSE connection
  receives only events published while subscribed (``?seq=`` resume drops
  already-seen ``reply.chunk`` events received on that same connection). Agent
  runs are spawned as tasks (never awaited in the request); their chunks and
  finals fan out on the bus AND land on the transcript (transcript ⊇ SSE).
- **Pipelines** (test-long-running-tasks) — a chat turn whose route carries
  ``pipeline`` (or an opencode/change-request follow-up in a session whose
  ``pipeline.json`` kind is ``coding``) runs a ``PipelineRunner`` via
  :mod:`bob_harness.gateway.pipeline_dispatch` (shared with Discord). Its
  ``[status]`` lines go out as ``source="status"`` chunks and land on the
  transcript as ``system`` notes (milestones only, not periodic ticks); ``GET /api/session/{id}`` exposes
  ``pipeline`` (pipeline.json or null). ``agents_refs`` keys are
  ``opencode`` / ``hermes:<profile>`` and refs are recorded from any event.
- **M-5b** — the reverse-proxy/``--proxy-headers`` fold lives in
  ``bob_harness.supervisor._serve`` driven by ``cfg.server.behind_proxy``; this
  module only reads it (nothing here is socket-level).
- **Default wiring** — with no injected ``router_brain`` a real
  ``RouterBrain(cfg, bus=bus)`` is constructed (outside tests); with no
  ``adapters`` mapping the ``bob_harness.adapters`` registry lazily constructs the
  real hermes/opencode adapter per agent name on first use — the PoC gateway
  only GUARANTEES the injected fake path end-to-end. ``taskloop_`` is the
  task-loop instance behind ``POST /api/tasks/answer`` (supervisor wiring);
  when ``None`` that write route answers ``503 task loop not wired`` while
  the read-only task routes still serve from the TaskStore.
"""

from __future__ import annotations

import asyncio
import contextlib
import hmac
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

import yaml
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, Security
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ValidationError
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi.util import get_remote_address
from sse_starlette.sse import EventSourceResponse
from starlette.concurrency import run_in_threadpool
from yaml import safe_load as yaml_safe_load

from bob_harness.adapters import get as registry_get
from bob_harness.adapters.base import AgentRun, RunSpec
from bob_harness.bus import Bus
from bob_harness.commands import CommandContext, CommandRegistry, CommandResult, default_registry
from bob_harness.config import HarnessConfig
from bob_harness.errors import SessionFSMError
from bob_harness.gateway.overview import build_overview, router_today, task_counts
from bob_harness.gateway.pipeline_dispatch import (
    dispatch,
    opencode_workdir,
    ref_key,
    relay_status,
    remember_ref,
    status_text,
)
from bob_harness.gateway.pipeline_dispatch import (
    route_line as format_route_line,
)
from bob_harness.gateway.reply_format import with_split
from bob_harness.gateway.spa import (
    NOT_BUILT_DETAIL,
    SPA_DIR,
    SPA_ROUTES,
    mount_assets,
    spa_index_response,
)
from bob_harness.gateway.ui_sessions import UiSessionStore
from bob_harness.memory import MemoryEngine
from bob_harness.persist import read_jsonl
from bob_harness.pipelines import load_pipeline_state
from bob_harness.router import (
    Route,
    RouterBrain,
    lookup_agent_ref,
    resolve_run_profile,
    validate_handoff_block,
)
from bob_harness.runs import read_run_snapshot, unowned_run_snapshot
from bob_harness.session import ACCEPTS_USER_MESSAGE, BUSY_STATES, Session
from bob_harness.session_manager import SessionManager
from bob_harness.skills import SkillsEngine
from bob_harness.tasks import TaskSchemaError, TaskStore

__all__ = ["create_app"]

_LOG = logging.getLogger("bob_harness.gateway")

# The generic 5.3 id guard (superset of base32 — kept uniform across id routes).
_ID_GUARD = re.compile(r"^[a-zA-Z0-9-_]{1,64}$")

# R11 scheduler route id guard: 8-char base32 (A-Z2-7), uniform with session ids
# (a bad job id is 404 via _not_found(), never 403).
_JOB_ID_GUARD = re.compile(r"^[A-Z2-7]{8}$")

_COOKIE_NAME = "bob_harness_session"
_COOKIE_MAX_AGE_S = 30 * 24 * 60 * 60  # 30 days (D6)
_LOGIN_FAILURE = "invalid or missing API key"
_TITLE_MAX = 80

# R5 runs ledger lands with R9/R10; until then the presence check only.
_RUNS_LEDGER_FILENAME = "runs.jsonl"

def _unauthorized() -> HTTPException:
    return HTTPException(
        status_code=401, detail=_LOGIN_FAILURE, headers={"WWW-Authenticate": "APIKey"}
    )


def _not_found(detail: str = "not found") -> HTTPException:
    """404-not-403 (5.3): the ONLY id-route lookup failure."""
    return HTTPException(status_code=404, detail=detail)


def _storage_failure() -> HTTPException:
    # F7: an OSError (disk full/ENOSPC) at a persistence write is an honest 503.
    return HTTPException(status_code=503, detail="storage failure")


_GATE_EVENT_PREFIX = "gate_"


def _sanitize_event(event: dict) -> dict:
    """ARCH 5.3: gate question/answer text never leaves the process over the
    API. Keep kind+ts (the timeline stays visible); gate_* event data is
    dropped — gate_opened keeps only a size hint. events.jsonl on disk keeps
    full payloads (taskloop resume/recovery read them there)."""
    kind = event.get("kind")
    if not isinstance(kind, str) or not kind.startswith(_GATE_EVENT_PREFIX):
        return event
    sanitized = dict(event)
    if kind == "gate_opened":
        question = sanitized.get("data")
        q_len = len(question.get("question", "")) if isinstance(question, dict) else 0
        sanitized["data"] = {"question_len": q_len}
    else:
        sanitized["data"] = None
    return sanitized


class ChatIn(BaseModel):
    """JSON body of ``POST /api/chat`` (form-encoded bodies are parsed manually)."""

    text: str
    session_id: str | None = None


class HandoffIn(BaseModel):
    """JSON body of ``POST /api/handoff``."""

    session_id: str
    text: str


class AnswerIn(BaseModel):
    """JSON body of ``POST /api/tasks/answer/{task_id}`` (2.11/D18)."""

    text: str


def _command_response(result: CommandResult, raw_session_id: str | None) -> Response:
    """Answer a harness command as JSON: ``session_id`` is the session the
    web UI pins next (``None`` with ``new_session`` = unpin). A switch to a
    running session is allowed (fix-blocked-sessions): its ``data`` carries
    the state and the live ``run`` snapshot."""
    session_id = result.switch_session or (None if result.new_session else raw_session_id)
    return JSONResponse(
        {
            "command": result.command,
            "ok": result.ok,
            "text": result.text,
            "session_id": session_id,
            "new_session": result.new_session,
            "data": result.data,
        }
    )


def create_app(
    cfg: HarnessConfig,
    bus: Bus,
    manager: SessionManager,
    *,
    router_brain: RouterBrain | None = None,
    adapters: (
        Mapping[str, object]
        | Callable[[str], object]
        | None
    ) = None,
    test_limiter: Limiter | None = None,
    taskloop_: object | None = None,
    scheduler_: object | None = None,
    commands_: CommandRegistry | None = None,
    spa_dir: Path | None = None,
) -> FastAPI:
    """Build the full R6 gateway over the shared ``cfg``/``bus``/``manager``.

    ``router_brain`` defaults to ``RouterBrain(cfg, bus=bus)`` (the real model
    path, constructed outside tests). ``adapters`` accepts a mapping
    (agent name -> adapter-ish object, or a factory callable taking the agent
    name) or a single factory callable; ``None`` lazily resolves through the
    :mod:`bob_harness.adapters` registry with the full config. ``test_limiter``
    swaps the in-memory slowapi limiter (tests injecting one otherwise build
    their own app). ``taskloop_`` (R10/D18) wires ``POST /api/tasks/answer``;
    with ``None`` the gate answer write answers 503 ``task loop not wired``
    (the task LIST/DETAIL read routes still work through a local
    :class:`~bob_harness.tasks.TaskStore`). ``scheduler_`` (R11) wires the
    ``/api/schedule`` routes the same way ``taskloop_`` wires
    ``POST /api/tasks/answer``; with ``None`` the schedule routes answer
    503 ``scheduler not wired`` (``/materials`` still carries its empty
    ``schedule_jobs`` list). ``commands_`` injects the harness command
    registry consulted by ``POST /api/chat`` (default
    :func:`~bob_harness.commands.default_registry`). ``spa_dir`` points the
    web UI at another built bundle (tests; default
    :data:`~bob_harness.gateway.spa.SPA_DIR`).
    """
    limiter = test_limiter if test_limiter is not None else Limiter(key_func=get_remote_address)
    brain = router_brain if router_brain is not None else RouterBrain(cfg, bus=bus)
    api_key = cfg.api_key
    ui_user = cfg.ui.username
    ui_password = cfg.ui.password_value()  # None = UI login not configured
    fingerprint = hmac.new(
        api_key.encode("utf-8"),
        b"ui-cred-v1|" + ui_user.encode("utf-8") + b"|" + (ui_password or "").encode("utf-8"),
        "sha256",
    ).hexdigest()  # server-side only: scopes the session store, never sent anywhere
    ui_sessions = UiSessionStore(
        Path(cfg.storage.data_dir) / "state" / "ui_sessions.json",
        fingerprint=fingerprint,
        ttl_s=_COOKIE_MAX_AGE_S,
    )
    task_store = TaskStore(cfg)
    started_at = time.monotonic()  # /api/overview uptime
    commands = commands_ if commands_ is not None else default_registry()
    web_dir = spa_dir if spa_dir is not None else SPA_DIR
    if not (web_dir / "index.html").is_file():
        _LOG.warning("%s (looked in %s)", NOT_BUILT_DETAIL, web_dir)

    @contextlib.asynccontextmanager
    async def lifespan(app_: FastAPI) -> AsyncIterator[None]:
        """R4: on shutdown, mark the app so ending runs never flush queued
        messages into a new run."""
        app_.state.shutting_down = False
        try:
            yield
        finally:
            app_.state.shutting_down = True

    app = FastAPI(title="bob-harness-gateway", lifespan=lifespan)
    app.state.shutting_down = False
    app.state.limiter = limiter
    app.state.ui_sessions = ui_sessions
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.add_middleware(SlowAPIMiddleware)
    app.state.agent_tasks: set[asyncio.Task] = set()

    adapter_cache: dict[str, AgentRun] = {}

    api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)

    async def require_api_key(
        key: str | None = Security(api_key_header),
    ) -> None:
        """D6/5.2: the bare header dependency (constant-time compare)."""
        if key is None or not hmac.compare_digest(key, api_key):
            raise _unauthorized()

    def _is_authenticated(request: Request) -> bool:
        """Valid ``X-API-Key`` header OR a live server-side UI session cookie."""
        key = request.headers.get("X-API-Key")
        if key is not None and hmac.compare_digest(key.encode("utf-8"), api_key.encode("utf-8")):
            return True
        return ui_sessions.validate(request.cookies.get(_COOKIE_NAME))

    async def require_auth(
        request: Request, key: str | None = Security(api_key_header)
    ) -> None:
        """Route auth: valid ``X-API-Key`` header OR valid session cookie."""
        if not _is_authenticated(request):
            raise _unauthorized()

    def _resolve_adapter(agent: str) -> AgentRun:
        """Adapter for ``agent`` (mapping / factory / registry), cached per app."""
        cached = adapter_cache.get(agent)
        if cached is not None:
            return cached
        if adapters is None:
            adapter: AgentRun = registry_get(agent, cfg)
        elif callable(adapters):
            adapter = adapters(agent)  # type: ignore[assignment]
        else:
            entry = adapters.get(agent)
            if entry is None:
                raise HTTPException(status_code=503, detail=f"no adapter wired for {agent!r}")
            # A bare factory function (no run()) is called with the agent name;
            # an adapter-ish object is used verbatim.
            adapter = entry(agent) if callable(entry) and not hasattr(entry, "run") else entry
        adapter_cache[agent] = adapter
        return adapter

    def _assemble_prompt(session: Session, route: Route, text: str) -> str:
        """Chat prompt: memory digests when ``route.need_context`` and skill
        bodies for ``route.skill_hints`` (both best-effort — engine failures
        degrade to the raw input), then the input always last."""
        del session  # the digest engines read the shared data_dir, not the transcript
        sections: list[str] = []
        if route.need_context:
            try:
                memory_engine = MemoryEngine(cfg, bus)
                digests = [memory_engine.digest(name) for name in ("MEMORY", "USER", "lessons")]
                memory = "\n".join(digest for digest in digests if digest)
                if memory:
                    sections.append(f"### Memory digest\n{memory}")
            except Exception as exc:  # noqa: BLE001 — enrichment must never block a run
                _LOG.warning("gateway prompt: memory digests unavailable: %s", exc)
        if route.skill_hints:
            try:
                skill_engine = SkillsEngine(cfg)
                bodies = []
                for name in route.skill_hints:
                    body = skill_engine.get_skill_body(name)
                    if body:
                        bodies.append(f"#### skill: {name}\n{body}")
                if bodies:
                    sections.append("### Skills\n" + "\n\n".join(bodies))
            except Exception as exc:  # noqa: BLE001
                _LOG.warning("gateway prompt: skill bodies unavailable: %s", exc)
        sections.append(f"## Input\n{text}")
        return "\n\n".join(sections)

    def _transcript_length(session: Session) -> int:
        try:
            return len(read_jsonl(session.transcript_path))
        except (OSError, ValueError):
            return 0

    def _just_fell_back(session: Session, pre_len: int) -> bool:
        """Whether route_async appended the R5 fallback banner (a ``system``
        transcript note) since ``pre_len`` — the m4b web marker is derived from
        the ledger-backed transcript banner data."""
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

    async def _write_stopped(session: Session, agent: str | None, reason: str) -> None:
        """The ``[stopped] <reason>`` final of a run stopped before its task
        ran (routing placeholder, or a task cancelled before its first step)."""
        text = f"[stopped] {reason}"
        meta = with_split(
            {"agent": agent, "cost": None, "duration_s": 0.0, "failed": True, "stopped": True},
            text,
        )
        await bus.publish("reply.final", {"session_id": session.id, "text": text, "meta": meta})
        await session.append_event("agent_final", {"text": text, "meta": meta})

    async def _stop_before_spawn(session: Session, agent: str | None, reason: str) -> None:
        """R3: a ``/stop`` landed on the placeholder entry (routing window):
        no adapter run is spawned; the turn ends ``failed`` (accepts the next
        message) and the entry is dropped."""
        try:
            await _write_stopped(session, agent, reason)
            try:
                await manager.move(session, "failed")
            except SessionFSMError as exc:
                _LOG.warning("session %s stop before spawn: %s", session.id, exc)
        finally:
            manager.runs.finish(session.id, None)

    async def _run_agent(
        session: Session, adapter: AgentRun, spec: RunSpec, route: Route, key: str | None
    ) -> None:
        """One spawned agent run (chat or handoff): relay the stream onto the
        bus + transcript, then move the session ``relaying`` -> ``idle``.

        ``key`` is the ``agents_refs`` key for refs seen on ANY event (a run
        that fails after ``started`` still records its ref); ``None`` for
        pipeline runs, which record their per-phase refs themselves. Pipeline
        ``[status]`` lines (``system`` events with text) are relayed as
        ``source="status"`` chunks; milestones are persisted as ``system`` notes.

        The run is tracked in ``manager.runs`` (attached by :func:`_spawn`):
        status lines update it; the first final marks it settling (a ``/stop``
        then answers "already finishing"); a ``/stop`` cancels the task, which
        closes the adapter stream (``aclosing``: the process-group kill runs
        before the cancel returns) and writes ``[stopped] <reason>``. A cancel
        without a stop reason (shutdown) propagates."""
        started = time.perf_counter()
        seq = 0
        runs = manager.runs

        async def _chunk(text: str) -> None:
            nonlocal seq
            seq += 1
            await bus.publish(
                "reply.chunk",
                {"session_id": session.id, "seq": seq, "text": text, "source": "agent"},
            )
            await session.append_event("agent_chunk", {"seq": seq, "text": text, "source": "agent"})

        async def _final(text: str, *, failed: bool, stopped: bool = False) -> None:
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
            meta = with_split(meta, text)
            await bus.publish("reply.final", {"session_id": session.id, "text": text, "meta": meta})
            await session.append_event("agent_final", {"text": text, "meta": meta})

        terminal_seen = False
        shutdown = False
        try:
            stream = adapter.run(spec)
            closing = (
                contextlib.aclosing(stream)
                if hasattr(stream, "aclose")
                else contextlib.nullcontext(stream)
            )
            async with closing:
                async for event in stream:
                    # P7 impl step (1) + D6: record the adapter's per-agent session
                    # ref (multi-turn continuity) from ANY event that carries it.
                    if key is not None and event.session_ref:
                        await remember_ref(session, key, event.session_ref)
                    status = status_text(event)
                    if status is not None:
                        await relay_status(bus, session, status)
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
                        await _final(f"[run failed] {event.error or 'unknown error'}", failed=True)
                        break
                    elif event.kind in ("started", "system"):
                        continue  # not relayed (documented PoC contract)
            if not terminal_seen:
                await _final("[run failed] adapter stream ended without a final event", failed=True)
        except asyncio.CancelledError:
            reason = runs.cancel_reason(session.id)
            if reason is None:
                shutdown = True
                raise  # shutdown: unchanged
            current = asyncio.current_task()
            if current is not None:
                # R8: a user stop is handled, not propagated. Known limit: a
                # second cancel() landing before this point (e.g. shutdown
                # racing a /stop) leaves cancelling() > 0 after one uncancel;
                # it is then delivered at the next await (in _final or the
                # settle) and ends the task as a shutdown would.
                current.uncancel()
            await _final(f"[stopped] {reason}", failed=True, stopped=True)
        except Exception as exc:  # noqa: BLE001 — honest terminal, never crash
            _LOG.exception("agent run failed for session %s", session.id)
            await _final(f"[run failed] internal error: {exc}", failed=True)
        finally:
            await _settle_run(session, shutdown=shutdown)

    async def _post_run_moves(session: Session) -> None:
        try:
            await manager.move(session, "relaying")
            await manager.move(session, "idle")
        except SessionFSMError as exc:
            _LOG.warning("session %s post-run moves skipped: %s", session.id, exc)

    async def _settle_run(session: Session, *, shutdown: bool) -> None:
        """End of a run (R1/R2/R4): take the queue while still busy, move
        ``relaying`` -> ``idle`` (shielded: a cancel cannot abort it half-way),
        take what queued meanwhile, then either keep the entry as a
        continuation and start the flush turn (queue non-empty, session idle,
        no shutdown) or drop the entry owned by this task — the drop sits in
        the innermost ``finally`` so it ALWAYS runs. Nothing awaits between
        the last ``take_queue`` and ``continue_``/``finish``, so no message
        can slip between them."""
        runs = manager.runs
        task = asyncio.current_task()
        flushing = False
        try:
            queued = runs.take_queue(session.id)
            await asyncio.shield(_post_run_moves(session))
            queued += runs.take_queue(session.id)
            if queued:
                if shutdown or getattr(app.state, "shutting_down", False):
                    _LOG.info("session %s: %d queued message(s) dropped at shutdown",
                              session.id, len(queued))
                elif session.state != "idle":
                    _LOG.warning("session %s ended %s: %d queued message(s) dropped",
                                 session.id, session.state, len(queued))
                    await _announce_dropped(session, len(queued))
                else:
                    runs.continue_(session.id)
                    flushing = True
                    _spawn_flush(session, "\n\n".join(queued))
        finally:
            if not flushing:
                runs.finish(session.id, task)

    async def _announce_dropped(session: Session, count: int) -> None:
        """Tell the user (bus + transcript note) that queued messages were
        dropped because the run did not end cleanly; best effort."""
        note = f"[harness] dropped {count} queued message(s) — the run did not end cleanly"
        try:
            await bus.publish(
                "reply.chunk",
                {"session_id": session.id, "seq": None, "text": note, "source": "system"},
            )
            await session.append_event("system", {"note": note})
        except Exception as exc:  # noqa: BLE001 — never break the settle
            _LOG.warning("session %s drop note not written: %s", session.id, exc)

    def _reap_unstarted(session: Session, route: Route, task: asyncio.Task) -> None:
        """Done callback: a task cancelled before its first step never ran its
        body (nor its ``finally``), so its entry is still attached. Drop it
        and, for a user stop, settle the session ``failed`` with the stopped
        final."""
        if not task.cancelled():
            return
        reason = manager.runs.cancel_reason(session.id)
        if manager.runs.finish(session.id, task) is None:
            return  # the run's own finally already settled it
        _LOG.warning("session %s run cancelled before it started", session.id)
        if reason is None or getattr(app.state, "shutting_down", False):
            return
        settle = asyncio.get_running_loop().create_task(_settle_unstarted(session, route, reason))
        app.state.agent_tasks.add(settle)
        settle.add_done_callback(app.state.agent_tasks.discard)

    async def _settle_unstarted(session: Session, route: Route, reason: str) -> None:
        await _write_stopped(session, route.agent, reason)
        try:
            await manager.move(session, "failed")
        except SessionFSMError as exc:
            _LOG.warning("session %s unstarted run not settled: %s", session.id, exc)

    def _spawn(
        session: Session,
        adapter: AgentRun,
        spec: RunSpec,
        route: Route,
        key: str | None,
        *,
        pipeline: str | None = None,
    ) -> None:
        """Start the run task and attach it to the session's registry entry
        (registered by the caller before routing / spawning)."""
        task = asyncio.create_task(_run_agent(session, adapter, spec, route, key))
        app.state.agent_tasks.add(task)
        task.add_done_callback(app.state.agent_tasks.discard)
        task.add_done_callback(lambda done: _reap_unstarted(session, route, done))
        manager.runs.attach(session.id, task, agent=route.agent, pipeline=pipeline)

    # ------------------------------------------------------------------
    # Unauthenticated routes
    # ------------------------------------------------------------------
    @app.get("/healthz")
    async def healthz() -> dict[str, bool]:
        """Minimal liveness: ``{"ok": true}`` — no version, no extra fields."""
        return {"ok": True}

    async def spa_page(request: Request) -> Response:
        """The web UI (SPA ``index.html``), served ONLY to authenticated
        callers (session cookie or ``X-API-Key``); everyone else is
        redirected (303) to ``/login``."""
        if not _is_authenticated(request):
            return RedirectResponse("/login", status_code=303)
        return spa_index_response(web_dir)

    for spa_route in SPA_ROUTES:
        app.add_api_route(spa_route, spa_page, methods=["GET", "HEAD"], include_in_schema=False)

    @app.api_route("/login", methods=["GET", "HEAD"], include_in_schema=False)
    async def login_page(request: Request) -> Response:
        """The SPA login page (public); an authenticated caller goes
        straight to ``/``."""
        if _is_authenticated(request):
            return RedirectResponse("/", status_code=303)
        return spa_index_response(web_dir)

    mount_assets(app, web_dir)  # public hashed bundle files (/assets/*)

    @app.get("/api/login/status")
    async def login_status() -> dict[str, bool]:
        """Public: whether the username/password web login is configured
        (``BOB_HARNESS_UI_PASSWORD`` set). No other fields."""
        return {"configured": ui_password is not None}

    @app.post("/api/login")
    @limiter.limit(lambda: f"{cfg.rate_limit.per_minute}/minute")
    async def login(request: Request) -> Response:
        """Issue the HttpOnly session cookie (an opaque random token, 30-day
        max-age, samesite=lax) for either ``{username, password}`` (the web UI
        login page; ``503`` when no UI password is configured, ``401`` without
        ``WWW-Authenticate`` on mismatch) or ``{"api_key": ...}`` (automation;
        ``401`` + ``WWW-Authenticate: APIKey`` on mismatch). JSON or form body,
        parsed manually (no pydantic body model, so no 422 input echo);
        constant-time compares; submitted values are never logged or echoed.
        Non-string credentials are rejected (401). A successful form-encoded
        username/password login (the login form posted without JS) answers
        ``303`` -> ``/``; every other success answers ``{"ok": true}``.
        Rate-limited as a write."""
        data: Mapping[str, object] = {}
        content_type = request.headers.get("content-type", "").lower()
        if content_type.startswith("application/json"):
            body = await request.body()
            try:
                parsed = json.loads(body) if body else {}
            except ValueError as exc:
                raise HTTPException(status_code=422, detail="invalid JSON body") from exc
            data = parsed if isinstance(parsed, dict) else {}
        elif content_type.startswith("application/x-www-form-urlencoded"):
            data = await request.form()
        else:
            raise HTTPException(status_code=415, detail="use JSON or form-encoded login")
        via_form = content_type.startswith("application/x-www-form-urlencoded")
        credential_login = "username" in data or "password" in data
        if credential_login:
            if ui_password is None:
                raise HTTPException(status_code=503, detail="web UI login is not configured")
            username = data.get("username")
            password = data.get("password")
            if not isinstance(username, str) or not isinstance(password, str):
                raise HTTPException(status_code=401, detail="invalid username or password")
            # Both compares always run (no short-circuit timing hint).
            user_ok = hmac.compare_digest(username.encode("utf-8"), ui_user.encode("utf-8"))
            pass_ok = hmac.compare_digest(password.encode("utf-8"), ui_password.encode("utf-8"))
            if not (user_ok and pass_ok):
                raise HTTPException(status_code=401, detail="invalid username or password")
        else:
            key = data.get("api_key")
            if not isinstance(key, str) or not hmac.compare_digest(
                key.encode("utf-8"), api_key.encode("utf-8")
            ):
                raise _unauthorized()
        try:
            # Re-login replaces the caller's previous session (no orphans).
            ui_sessions.revoke(request.cookies.get(_COOKIE_NAME))
            token = ui_sessions.issue(ui_user)
        except OSError as exc:
            raise _storage_failure() from exc
        # A natively posted login form (no JS) lands on the chat page; JSON
        # callers (the page's fetch, scripts) and the api_key form keep {"ok": true}.
        response: Response
        if credential_login and via_form:
            response = RedirectResponse("/", status_code=303)
        else:
            response = JSONResponse({"ok": True})
        response.set_cookie(
            _COOKIE_NAME,
            token,
            max_age=_COOKIE_MAX_AGE_S,
            httponly=True,
            samesite="lax",
            path="/",
        )
        return response

    @app.post("/api/logout")
    async def logout(request: Request) -> Response:
        """Revoke the caller's server-side UI session (if any) and clear the
        cookie. No auth, idempotent. JSON only (``415`` otherwise): a
        cross-site HTML form cannot send ``application/json``, so another
        site cannot log the user out (CSRF)."""
        if not request.headers.get("content-type", "").lower().startswith("application/json"):
            raise HTTPException(status_code=415, detail="use a JSON logout request")
        try:
            ui_sessions.revoke(request.cookies.get(_COOKIE_NAME))
        except OSError as exc:
            raise _storage_failure() from exc
        response = JSONResponse({"ok": True})
        response.delete_cookie(_COOKIE_NAME, path="/", httponly=True, samesite="lax")
        return response

    async def _start_turn(session: Session, text: str, *, created_new: bool = False) -> dict:
        """Route + spawn one chat turn for ``text`` (the ``user`` line is
        already on the transcript) and return the chat JSON body. The caller
        holds the session's registry entry (a placeholder from :func:`chat`,
        or the continuation of a queue flush); every early exit drops it
        (``finish(sid, None)``), and a ``/stop`` that landed on it before the
        spawn ends the turn ``failed`` with a stopped final (R3). Raises
        :class:`HTTPException` (409 FSM, 422, 503) like the chat route."""
        pre_len = _transcript_length(session)
        try:
            try:
                if session.state != "routing":
                    try:
                        await manager.move(session, "routing")
                    except OSError as exc:
                        raise _storage_failure() from exc
                route = await brain.route_async(text, session=session, session_manager=manager)
            except SessionFSMError as exc:
                raise HTTPException(
                    status_code=409, detail=f"illegal session transition: {exc}"
                ) from exc
            fallback_engaged = _just_fell_back(session, pre_len)
            reason = manager.runs.cancel_reason(session.id)
            if reason is not None:
                await _stop_before_spawn(session, route.agent, reason)
                return {
                    "session_id": session.id,
                    "state": session.state,
                    "route": route.model_dump(),
                    "fallback": fallback_engaged,
                    "stopped": True,
                }
            # 503 honestly BEFORE the route line (dispatch resolves the adapter);
            # a pipeline turn (router field or coding-session follow-up) gets a
            # PipelineRunner behind the same AgentRun protocol.
            run = dispatch(
                cfg,
                session,
                route,
                text,
                resolve_adapter=_resolve_adapter,
                single_prompt=lambda r: _assemble_prompt(session, r, text),
            )
            route = run.route
            route_line = format_route_line(route, run.pipeline)
            await bus.publish(
                "reply.chunk",
                {"session_id": session.id, "seq": 0, "text": route_line, "source": "router"},
            )
            router_data = {"agent": route.agent, "task_title": route.task_title}
            if run.pipeline:
                router_data["pipeline"] = run.pipeline
            try:
                await session.append_event("router", router_data)
            except OSError as exc:
                raise _storage_failure() from exc
            if fallback_engaged:
                await bus.publish(
                    "reply.chunk",
                    {
                        "session_id": session.id,
                        "seq": None,
                        "text": "routed by fallback rules",
                        "source": "system",
                    },
                )
            if created_new and route.task_title:
                try:
                    session.rename(route.task_title[:_TITLE_MAX])
                except OSError as exc:
                    raise _storage_failure() from exc
            try:
                await manager.move(session, "agent_running")
            except OSError as exc:
                raise _storage_failure() from exc
            reason = manager.runs.cancel_reason(session.id)
            if reason is not None:
                await _stop_before_spawn(session, route.agent, reason)
                return {
                    "session_id": session.id,
                    "state": session.state,
                    "route": route.model_dump(),
                    "fallback": fallback_engaged,
                    "stopped": True,
                }
            _spawn(
                session,
                run.adapter,
                run.spec,
                route,
                None if run.pipeline else ref_key(cfg, route),
                pipeline=run.pipeline,
            )
        except BaseException as exc:
            # Early exit: never leave the session stuck mid-turn (a busy state
            # without an entry reads as "owned by the task loop/scheduler") — except at
            # shutdown (a cancel without a stop reason), where it propagates
            # untouched. Then drop the entry.
            try:
                shutdown = (
                    isinstance(exc, asyncio.CancelledError)
                    and manager.runs.cancel_reason(session.id) is None
                )
                if not shutdown and session.state in ("routing", "agent_running"):
                    try:
                        await manager.move(session, "failed")
                    except Exception as move_exc:  # noqa: BLE001 — best effort
                        _LOG.warning(
                            "session %s not moved to failed after %r: %s",
                            session.id, exc, move_exc,
                        )
            finally:
                manager.runs.finish(session.id, None)
            raise
        return {
            "session_id": session.id,
            "state": session.state,
            "route": route.model_dump(),
            "fallback": fallback_engaged,
        }


    def _spawn_flush(session: Session, text: str) -> None:
        """Run the queued messages as the next turn (the ``user`` lines were
        written at queue time). The session's continuation entry stays
        registered, so messages arriving meanwhile queue onto it."""

        async def _flush() -> None:
            try:
                await _start_turn(session, text)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — honest terminal, never crash
                detail = exc.detail if isinstance(exc, HTTPException) else str(exc)
                _LOG.exception("queued turn for session %s not started", session.id)
                final = f"[run failed] queued messages not run: {detail}"
                meta = with_split({"agent": None, "cost": None, "failed": True}, final)
                try:
                    await bus.publish(
                        "reply.final", {"session_id": session.id, "text": final, "meta": meta}
                    )
                    await session.append_event("agent_final", {"text": final, "meta": meta})
                except Exception as note_exc:  # noqa: BLE001 — best effort
                    _LOG.warning("session %s flush failure not recorded: %s", session.id, note_exc)

        task = asyncio.create_task(_flush())
        app.state.agent_tasks.add(task)
        task.add_done_callback(app.state.agent_tasks.discard)

    # ------------------------------------------------------------------
    # Chat turn
    # ------------------------------------------------------------------
    @app.post("/api/chat", dependencies=[Depends(require_auth)])
    @limiter.limit(lambda: f"{cfg.rate_limit.per_minute}/minute")
    async def chat(request: Request) -> Response:
        """One chat turn: auth -> id guard -> harness command dispatch (a
        command is answered directly: no session, no router, no adapter) ->
        get_or_create -> route_async ->
        route line (+ fallback marker) -> spawn the adapter run task; the run
        streams via ``GET /api/chat/stream``. A message to a session with a
        live gateway run is queued (``{"queued": true, "position": n}``) and
        runs as the next turn when the run ends (D1); a busy session owned by
        the task loop/scheduler answers 409 (D6). A queued message whose
        transcript line cannot be written stays queued and the answer carries
        ``"warning": "transcript write failed"``. Answers JSON (form-encoded
        bodies are still accepted)."""
        if brain is None:  # pragma: no cover — constructor always provides one
            raise HTTPException(status_code=503, detail="router unavailable")

        content_type = request.headers.get("content-type", "").lower()
        if content_type.startswith("application/x-www-form-urlencoded"):
            form = await request.form()
            text = str(form.get("text") or "")
            raw_session_id = str(form.get("session_id") or "").strip() or None
        else:
            try:
                chat_in = ChatIn.model_validate_json(await request.body())
            except ValidationError as exc:
                raise HTTPException(status_code=422, detail="invalid chat body") from exc
            text = chat_in.text
            raw_session_id = (chat_in.session_id or "").strip() or None
        if not text or not text.strip():
            raise HTTPException(status_code=422, detail="text must be non-empty")

        if raw_session_id is not None and _ID_GUARD.fullmatch(raw_session_id) is None:
            raise _not_found()
        command_result = await commands.dispatch(
            text,
            CommandContext(
                cfg=cfg,
                manager=manager,
                surface="web",
                current_session_id=raw_session_id,
                runs=manager.runs,
            ),
        )
        if command_result is not None:
            _LOG.info("command /%s surface=web ok=%s", command_result.command, command_result.ok)
            return _command_response(command_result, raw_session_id)
        try:
            session = await manager.get_or_create(raw_session_id, channel_handle=None)
        except ValueError as exc:
            raise _not_found("unknown session id") from exc
        except OSError as exc:
            raise _storage_failure() from exc
        created_new = raw_session_id is None
        runs = manager.runs
        # R2: an entry (live run, routing placeholder or flush continuation)
        # means busy -> queue; a busy state without one is owned by the task
        # loop / scheduler (D6). No await between this check and the register
        # below.
        # Known limitation (pre-existing): the scheduler routes a session's
        # turn without a registry entry and without holding a busy state for
        # the whole routing window, so a chat message landing while it routes
        # can pass this check and start a second turn on the same session.
        if runs.active(session.id) or session.state not in ACCEPTS_USER_MESSAGE:
            position = runs.enqueue(session.id, text)
            if position is None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"session busy: {session.state}"
                        " (run owned by the task loop/scheduler)"
                    ),
                )
            queued_body: dict = {"queued": True, "position": position, "session_id": session.id}
            try:
                await session.append_event("user", {"text": text, "queued": True})
            except OSError as exc:
                # Already queued (it will run): say so honestly, no 500.
                _LOG.warning(
                    "session %s: queued message kept, transcript write failed: %s",
                    session.id, exc,
                )
                queued_body["warning"] = "transcript write failed"
            await bus.publish(
                "reply.chunk",
                {
                    "session_id": session.id,
                    "seq": None,
                    "text": (
                        f"queued ({position}) — runs when the current agent run finishes"
                        " · /stop to interrupt"
                    ),
                    "source": "system",
                },
            )
            return JSONResponse(queued_body)
        # R3: the placeholder covers the routing window (a /stop sets its reason).
        runs.register_pending(session.id, surface="web")
        try:
            await session.append_event("user", {"text": text})
        except BaseException as exc:
            runs.finish(session.id, None)  # any failure drops the placeholder
            if isinstance(exc, OSError):
                raise _storage_failure() from exc
            raise
        return JSONResponse(await _start_turn(session, text, created_new=created_new))

    # ------------------------------------------------------------------
    # SSE stream
    # ------------------------------------------------------------------
    @app.get("/api/chat/stream", dependencies=[Depends(require_auth)])
    @limiter.limit(lambda: f"{cfg.rate_limit.stream_per_minute}/minute")
    async def chat_stream(
        request: Request,
        session_id: str = Query(...),
        seq: int | None = Query(default=None),
        heartbeat_s: float = Query(default=15.0),
    ) -> EventSourceResponse:
        """SSE relay of one session's bus traffic: ``reply.chunk`` / ``reply.final``
        / ``session.status`` (``system.log`` NEVER exposed). ``heartbeat_s`` is a
        TEST override in ``(0, 60]`` seconds (default 15.0); ``seq`` drops already-
        seen chunks received on THIS connection (the bus is not replayable)."""
        if _ID_GUARD.fullmatch(session_id) is None:
            raise _not_found()
        try:
            await manager.get_or_create(session_id, channel_handle=None)
        except ValueError as exc:
            raise _not_found("unknown session id") from exc
        if heartbeat_s <= 0 or heartbeat_s > 60:
            raise HTTPException(status_code=422, detail="heartbeat_s must be in (0, 60]")

        async def event_source() -> AsyncIterator[dict]:
            sink_name = f"sse:{session_id}:{uuid.uuid4().hex}"
            queue = bus.subscribe(sink_name)
            internal_id = 0
            try:
                while True:
                    try:
                        topic, payload = await asyncio.wait_for(queue.get(), timeout=heartbeat_s)
                    except TimeoutError:
                        yield {"event": "heartbeat", "data": ":"}
                        continue
                    if not isinstance(payload, dict) or payload.get("session_id") != session_id:
                        continue
                    if topic == "reply.chunk":
                        chunk_seq = payload.get("seq")
                        if seq is not None and isinstance(chunk_seq, int) and chunk_seq <= seq:
                            continue
                        internal_id += 1
                        event_id = str(chunk_seq) if isinstance(chunk_seq, int) else str(internal_id)
                        yield {
                            "event": "reply.chunk",
                            "id": event_id,
                            "data": json.dumps(
                                {
                                    "session_id": session_id,
                                    "seq": chunk_seq,
                                    "text": payload.get("text"),
                                    "source": payload.get("source"),
                                }
                            ),
                        }
                    elif topic == "reply.final":
                        internal_id += 1
                        yield {
                            "event": "reply.final",
                            "id": str(internal_id),
                            "data": json.dumps(payload),
                        }
                    elif topic == "session.status":
                        internal_id += 1
                        yield {
                            "event": "session.status",
                            "id": str(internal_id),
                            "data": json.dumps(payload),
                        }
                    # system.log and every other topic are NEVER exposed here.
            finally:
                bus.unsubscribe(sink_name)

        return EventSourceResponse(event_source())

    # ------------------------------------------------------------------
    # Session meta + transcript tail
    # ------------------------------------------------------------------
    @app.get("/api/sessions", dependencies=[Depends(require_auth)])
    async def list_sessions(archived: bool | None = Query(default=None)) -> Response:
        """Meta-only listing (no transcript content): one row per session dir,
        unreadable metas skipped; ``?archived=true|false`` (default excludes)."""
        rows: list[dict] = []
        root = manager.sessions_root
        if root.is_dir():
            for directory in sorted(root.iterdir()):
                if not directory.is_dir():
                    continue
                row = _meta_row(directory, str(directory.name))
                if row is None:
                    continue  # unreadable meta: skipped per the 7.2 contract
                if archived is None:
                    if row["archived"]:
                        continue
                elif row["archived"] != archived:
                    continue
                rows.append(row)
        return JSONResponse(rows)

    def _meta_row(directory: Path, fallback_id: str) -> dict | None:
        """Meta-only row ``{session_id, state, title, created, updated, archived,
        running, stoppable}`` (``running``: a mid-run state; ``stoppable``: the
        run is gateway-owned, so ``/stop`` works); ``None`` when meta.json is
        missing/unreadable/non-mapping."""
        try:
            meta = json.loads((directory / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict):
            return None
        return {
            "session_id": str(meta.get("session_id") or fallback_id),
            "state": meta.get("state"),
            "title": meta.get("title"),
            "created": meta.get("created"),
            "updated": meta.get("updated"),
            "archived": bool(meta.get("archived")),
            "running": meta.get("state") in BUSY_STATES,
            "stoppable": manager.runs.active(str(meta.get("session_id") or fallback_id)),
        }

    @app.get("/api/session/{session_id}", dependencies=[Depends(require_auth)])
    async def session_transcript(
        session_id: str, tail: int = Query(default=100, ge=1, le=500)
    ) -> Response:
        """Transcript TAIL (``?tail=`` 1..500, default 100). ``../``/``%2e%2e``
        ids fail the guard first; unknown ids are 404 like any other."""
        if _ID_GUARD.fullmatch(session_id) is None:
            raise _not_found()
        directory = manager.sessions_root / session_id
        if directory.parent != manager.sessions_root or not directory.is_dir():
            raise _not_found()
        meta = _meta_row(directory, session_id)
        if meta is None:
            raise _not_found("unknown session id")
        try:
            events = read_jsonl(directory / "transcript.jsonl")[-tail:]
        except (OSError, ValueError):
            events = []
        # Read-side enrichment of finals recorded before the split existed
        # (the file on disk is never rewritten).
        for event in events:
            if not isinstance(event, dict) or event.get("kind") != "agent_final":
                continue
            data = event.get("data")
            if isinstance(data, dict):
                meta_in = data.get("meta")
                data["meta"] = with_split(
                    dict(meta_in) if isinstance(meta_in, dict) else {},
                    str(data.get("text") or ""),
                )
        run = None
        if meta["running"]:
            # Busy without an entry or run.json: the task loop / scheduler
            # runs it (read-only stand-in, no Stop).
            run = (
                manager.runs.snapshot(session_id)
                or read_run_snapshot(directory)
                or unowned_run_snapshot()
            )
        return JSONResponse(
            {
                "session_id": session_id,
                "title": meta["title"],
                "state": meta["state"],
                "events": events,
                "pipeline": load_pipeline_state(directory) or None,
                "run": run,
            }
        )

    # ------------------------------------------------------------------
    # Tasks: meta list/detail (2.9) + WAITING_INPUT gate answer (2.11/D18)
    # ------------------------------------------------------------------
    def _task_state(task_id: str) -> dict | None:
        """state.json of a picked-up task via the app-local TaskStore
        (corrupt/missing -> None). Ids beyond the guard stay 404."""
        try:
            return task_store.read_state(task_id)
        except (OSError, TypeError, ValueError):
            return None

    def _task_yaml_raw(task_id: str) -> dict:
        """Best-effort task.yaml mapping (skip-on-unreadable contract)."""
        try:
            raw = yaml_safe_load(
                (task_store.root / task_id / "task.yaml").read_text(encoding="utf-8")
            )
        except (OSError, yaml.YAMLError):
            raw = None
        return raw if isinstance(raw, dict) else {}

    @app.get("/api/tasks", dependencies=[Depends(require_auth)])
    async def list_tasks() -> Response:
        """Meta-only task listing (2.9/7.2): ``{id, state, title, depth,
        parent, updated}`` — title = task.yaml ``description[:80]``. No
        events, no result contents, no gate payloads, no raw ledger rows.
        Unreadable tasks are skipped; capped at 200 rows sorted by id."""
        rows: list[dict] = []
        try:
            ids = sorted(task_store.list_tasks())
        except OSError:
            ids = []
        for task_id in ids[:200]:
            state_data = _task_state(task_id)
            if state_data is None:
                continue  # unreadable/missing state: skipped per the 7.2 contract
            raw = _task_yaml_raw(task_id)
            if not raw:
                continue  # unreadable task.yaml: skipped
            description = raw.get("description")
            rows.append(
                {
                    "id": task_id,
                    "state": state_data.get("state"),
                    "title": description[:_TITLE_MAX]
                    if isinstance(description, str)
                    else "",
                    "depth": state_data.get("depth"),
                    "parent": state_data.get("parent"),
                    "updated": state_data.get("updated"),
                }
            )
        return JSONResponse(rows)

    @app.get("/api/task/{task_id}", dependencies=[Depends(require_auth)])
    async def task_detail(task_id: str) -> Response:
        """One task's meta detail (2.9/7.2): the SAFE task.yaml fields
        (description/origin/parent/depends_on/oneway + state.json depth), the
        last 100 events.jsonl lines (gate_* event data is sanitized: question
        length only), and result.md PRESENCE + size only. NEVER file contents
        beyond the task.yaml fields, NEVER gate payloads or raw ledger rows."""
        if _ID_GUARD.fullmatch(task_id) is None:
            raise _not_found()
        state_data = _task_state(task_id)
        if state_data is None:
            raise _not_found("unknown task id")
        raw = _task_yaml_raw(task_id)
        description = raw.get("description")
        depends_on = raw.get("depends_on")
        oneway = raw.get("oneway")
        parent = state_data.get("parent")
        if not isinstance(parent, str) or not parent:
            parent = raw.get("parent") if isinstance(raw.get("parent"), str) else None
        origin = state_data.get("origin")
        if not isinstance(origin, str) or not origin:
            origin = raw.get("origin") if isinstance(raw.get("origin"), str) else None
        try:
            events = read_jsonl(task_store.root / task_id / "events.jsonl")[-100:]
        except (OSError, ValueError):
            events = []
        result_path = task_store.root / task_id / "result.md"
        result_present = result_path.is_file()
        try:
            result_bytes = result_path.stat().st_size if result_present else None
        except OSError:  # pragma: no cover — race between is_file and stat
            result_present, result_bytes = False, None
        return JSONResponse(
            {
                "task_id": task_id,
                "state": state_data.get("state"),
                "task": {
                    "description": description if isinstance(description, str) else None,
                    "origin": origin,
                    "parent": parent,
                    "depth": state_data.get("depth"),
                    "depends_on": [
                        dep for dep in depends_on if isinstance(dep, str)
                    ] if isinstance(depends_on, list) else [],
                    "oneway": oneway if isinstance(oneway, bool) else False,
                },
                "events": [_sanitize_event(event) for event in events],
                "result_md": result_present,
                "result_md_bytes": result_bytes,
            }
        )

    @app.post("/api/tasks/answer/{task_id}", dependencies=[Depends(require_auth)])
    @limiter.limit(lambda: f"{cfg.rate_limit.per_minute}/minute")
    async def answer_task(request: Request, task_id: str) -> Response:
        """2.11/D18 gate answer: hand the text to ``taskloop.answer`` (the
        SAME resume path the Discord ``gate.answered`` event uses). Id guard
        + unknown task are 404 (never 403); a non-WAITING_INPUT task or a
        gate that is not live in this process (restart) is 409; no wired task
        loop is 503 ``task loop not wired``. Success: ``{ok, task_id,
        state}``."""
        if taskloop_ is None:
            raise HTTPException(status_code=503, detail="task loop not wired")
        if _ID_GUARD.fullmatch(task_id) is None:
            raise _not_found()
        state_data = _task_state(task_id)
        if state_data is None:
            raise _not_found("unknown task id")
        if state_data.get("state") != "WAITING_INPUT":
            raise HTTPException(
                status_code=409,
                detail=f"task {task_id}: not WAITING_INPUT "
                f"(state {state_data.get('state')}); cannot answer",
            )
        try:
            answer_in = AnswerIn.model_validate_json(await request.body())
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="invalid answer body") from exc
        if not answer_in.text or not answer_in.text.strip():
            raise HTTPException(status_code=422, detail="text must be non-empty")
        try:
            await taskloop_.answer(task_id, answer_in.text)
        except TaskSchemaError as exc:  # gate died in the meantime (restart)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        fresh = _task_state(task_id) or {}
        return JSONResponse({"ok": True, "task_id": task_id, "state": fresh.get("state")})

    # ------------------------------------------------------------------
    # Schedule routes (R11): list/create/delete jobs on the scheduler
    # ------------------------------------------------------------------
    @app.get("/api/schedule", dependencies=[Depends(require_auth)])
    async def list_schedule() -> Response:
        """R11 safe job listing: ``{"jobs": [id, kind, created_ts,
        schedule.type]}`` — the engine projection ONLY (never cron exprs,
        payloads, trigger internals or raw records). The per-job detail
        route ``GET /api/schedule/{job_id}`` (task 28) deliberately shows
        more: the schedule expression, next run, a payload summary and the
        last runs (``{ts, outcome}``) — never script arguments. 503 when the
        scheduler is not wired."""
        if scheduler_ is None:
            raise HTTPException(status_code=503, detail="scheduler not wired")
        return JSONResponse({"jobs": scheduler_.list_jobs()})

    @app.get("/api/schedule/{job_id}", dependencies=[Depends(require_auth)])
    async def schedule_detail(job_id: str) -> Response:
        """Task 28 job detail (``SchedulerEngine.job_detail``): schedule
        expression, next run, payload summary (run_script: script basename +
        argument count only) and the last 10 runs as ``{ts, outcome}``. The
        GENERIC id guard (config-seeded ids such as ``daily-report`` are not
        base32); guard misses and unknown ids are 404; 503 when not wired."""
        if scheduler_ is None:
            raise HTTPException(status_code=503, detail="scheduler not wired")
        if _ID_GUARD.fullmatch(job_id) is None:
            raise _not_found()
        try:
            detail = scheduler_.job_detail(job_id)
        except KeyError as exc:
            raise _not_found("unknown job id") from exc
        return JSONResponse(detail)

    @app.post("/api/schedule", dependencies=[Depends(require_auth)])
    @limiter.limit(lambda: f"{cfg.rate_limit.per_minute}/minute")
    async def create_schedule(request: Request) -> Response:
        """R11 job create: one raw JSON job spec dict handed to
        ``scheduler_.add_job`` (the duck-typed ``bob_harness.scheduler`` contract).
        503 when not wired; 422 for an unreadable/non-mapping body or a
        rejected spec (the SchedulerError detail); 409 on a duplicate job id;
        500 for unexpected engine failures. Success 201 ``{ok,
        job={id, kind, created_ts}}``."""
        if scheduler_ is None:
            raise HTTPException(status_code=503, detail="scheduler not wired")
        try:
            payload = json.loads(await request.body())
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="invalid schedule body") from exc
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="invalid schedule body")
        from bob_harness.scheduler import SchedulerError  # lazy: app.py stays scheduler-free

        try:
            job = await scheduler_.add_job(payload)
        except SchedulerError as exc:
            detail = str(exc)
            raise HTTPException(
                status_code=409 if "already exists" in detail else 422, detail=detail
            ) from exc
        except Exception as exc:
            raise HTTPException(status_code=500, detail="schedule create failed") from exc
        return JSONResponse({"ok": True, "job": job}, status_code=201)

    @app.delete("/api/schedule/{job_id}", dependencies=[Depends(require_auth)])
    async def delete_schedule(job_id: str) -> Response:
        """R11 job delete: the base32 guard keeps bad ids a 404 (never 403);
        unknown ids are 404 through the engine ``KeyError``; 503 when the
        scheduler is not wired. Success ``{ok, job_id}``."""
        if scheduler_ is None:
            raise HTTPException(status_code=503, detail="scheduler not wired")
        if _JOB_ID_GUARD.fullmatch(job_id) is None:
            raise _not_found()
        try:
            await scheduler_.remove_job(job_id)
        except KeyError as exc:
            raise _not_found("unknown job id") from exc
        return JSONResponse({"ok": True, "job_id": job_id})

    # ------------------------------------------------------------------
    # Skills listing (task 28 dashboard)
    # ------------------------------------------------------------------
    @app.get("/api/skills", dependencies=[Depends(require_auth)])
    async def list_skills() -> Response:
        """Read-only skill listing for the web dashboard: ``{"skills":
        [{slug, name, description}], "count": n}``. Same skip rules as the
        index build; never rebuilds or writes ``INDEX.md``."""
        skills = SkillsEngine(cfg).list_skills()
        return JSONResponse({"skills": skills, "count": len(skills)})

    # ------------------------------------------------------------------
    # Handoff proxy
    # ------------------------------------------------------------------
    @app.post("/api/handoff", dependencies=[Depends(require_auth)])
    @limiter.limit(lambda: f"{cfg.rate_limit.per_minute}/minute")
    async def handoff(request: Request) -> Response:
        """Internal handoff: validate the 3.2 ``HANDOFF`` fence at the parent's
        depth (R5 helper), spawn the child via ``create_child``, route + run it;
        invalid/over-depth -> 422 with the reason."""
        try:
            handoff_in = HandoffIn.model_validate_json(await request.body())
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail="invalid handoff body") from exc
        session_id = handoff_in.session_id
        if not handoff_in.text or not handoff_in.text.strip():
            raise HTTPException(status_code=422, detail="text must be non-empty")
        if _ID_GUARD.fullmatch(session_id) is None:
            raise _not_found()
        try:
            session = await manager.get_or_create(session_id, channel_handle=None)
        except ValueError as exc:
            raise _not_found("unknown session id") from exc
        parsed = validate_handoff_block(
            handoff_in.text, max_depth=cfg.handoff.max_depth, depth=session.depth
        )
        if parsed is None:
            raise HTTPException(status_code=422, detail="invalid or over-depth handoff block")
        try:
            child = await manager.create_child(session, parsed)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except SessionFSMError as exc:
            raise HTTPException(status_code=409, detail=f"illegal session transition: {exc}") from exc
        prompt = str(parsed.get("prompt") or "")
        # The child holds a placeholder through routing (queue / stop work);
        # every early exit drops it.
        manager.runs.register_pending(child.id, surface="web")
        try:
            try:
                # Handoff children never run pipelines: keep the LLM's agent/profile.
                route = await brain.route_async(
                    prompt, session=child, session_manager=manager, finalize_pipeline=False
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
            adapter = _resolve_adapter(route.agent)
            route_line = f"[routed to {route.agent}] {route.task_title}"
            await bus.publish(
                "reply.chunk",
                {"session_id": child.id, "seq": 0, "text": route_line, "source": "router"},
            )
            await child.append_event(
                "router", {"agent": route.agent, "task_title": route.task_title}
            )
            await manager.move(child, "agent_running")
            spec = RunSpec(
                prompt=_assemble_prompt(child, route, prompt),
                profile=resolve_run_profile(cfg, route.agent, route.profile),
                workdir=opencode_workdir(cfg, child.id) if route.agent == "opencode" else None,
                resume_ref=lookup_agent_ref(cfg, child.agents_refs, route.agent, route.profile),
                timeout_s=getattr(cfg.agents, route.agent).timeout_s,
            )
            reason = manager.runs.cancel_reason(child.id)
            if reason is not None:
                await _stop_before_spawn(child, route.agent, reason)
            else:
                _spawn(child, adapter, spec, route, ref_key(cfg, route))
        except BaseException as exc:
            # Like _start_turn: a non-shutdown early exit never leaves the
            # child stuck mid-turn (busy without an entry reads as owned by
            # the task loop / scheduler); a shutdown cancel propagates as is.
            try:
                shutdown = (
                    isinstance(exc, asyncio.CancelledError)
                    and manager.runs.cancel_reason(child.id) is None
                )
                if not shutdown and child.state in ("routing", "agent_running"):
                    try:
                        await manager.move(child, "failed")
                    except Exception as move_exc:  # noqa: BLE001 — best effort
                        _LOG.warning(
                            "handoff child %s not moved to failed after %r: %s",
                            child.id, exc, move_exc,
                        )
            finally:
                manager.runs.finish(child.id, None)
            raise
        return JSONResponse(
            {
                "session_id": child.id,
                "parent_session": session.id,
                "state": child.state,
                "route": route.model_dump(),
            }
        )

    # ------------------------------------------------------------------
    # Dashboard overview (task 28)
    # ------------------------------------------------------------------
    def _all_session_rows() -> list[dict]:
        """Meta rows of every readable session (archived included)."""
        rows: list[dict] = []
        sessions_root = Path(cfg.storage.data_dir) / "sessions"
        if sessions_root.is_dir():
            for directory in sorted(sessions_root.iterdir()):
                if not directory.is_dir():
                    continue
                row = _meta_row(directory, str(directory.name))
                if row is not None:
                    rows.append(row)
        return rows

    @app.get("/api/overview", dependencies=[Depends(require_auth)])
    async def get_overview() -> Response:
        """Dashboard home summary (counts, agents, router counters, system
        usage); see :mod:`bob_harness.gateway.overview`. Names, counts and
        non-secret settings only; unreadable system readings are ``null``.
        ``user`` is the configured web UI username (single-user login) for
        the sidebar user row — never the password. The session/task/skill
        scans and system readings are blocking file I/O, so they run in a
        worker thread, off the event loop."""

        def _build() -> dict:
            return build_overview(
                cfg,
                session_rows=_all_session_rows(),
                task_store=task_store,
                scheduler_=scheduler_,
                started_at=started_at,
            )

        body = await run_in_threadpool(_build)
        body["user"] = ui_user
        return JSONResponse(body)

    # ------------------------------------------------------------------
    # Materials report (7.2)
    # ------------------------------------------------------------------
    def _materials_report() -> tuple[str, dict]:
        """The 7.2 live report: names/counts/sizes only — NEVER file contents,
        env values, or raw ledger rows (5.3 negatives)."""
        data_dir = Path(cfg.storage.data_dir)
        today = datetime.now(UTC).strftime("%Y-%m-%d")

        session_rows = _all_session_rows()

        memory_rows: list[dict] = []
        budgets = cfg.memory.budgets
        memory_root = data_dir / "memory"
        for filename, budget_key in (
            ("MEMORY.md", "memory_chars"),
            ("USER.md", "user_chars"),
            ("lessons.md", "lessons_chars"),
        ):
            file_path = memory_root / filename
            if not file_path.is_file():
                continue
            try:
                chars = len(file_path.read_text(encoding="utf-8"))
            except OSError as exc:  # pragma: no cover — unreadable memory is skipped
                _LOG.warning("materials: %s unreadable: %s", file_path, exc)
                continue
            memory_rows.append(
                {"file": filename, "chars": chars, "budget": int(getattr(budgets, budget_key))}
            )

        skill_names: list[str] = []
        index_chars = 0
        skills_root = data_dir / "skills"
        if skills_root.is_dir():
            skill_names = sorted(entry.name for entry in skills_root.iterdir() if entry.is_dir())
            index_path = skills_root / "INDEX.md"
            if index_path.is_file():
                try:
                    index_chars = len(index_path.read_text(encoding="utf-8"))
                except OSError:
                    index_chars = 0

        ledger_calls, ledger_fallbacks = router_today(data_dir)

        runs_rows: list[dict] = []
        runs_total = 0
        runs_path = data_dir / "state" / _RUNS_LEDGER_FILENAME
        if runs_path.is_file():
            try:
                ledger = read_jsonl(runs_path)
            except (OSError, ValueError):
                ledger = []
            runs_total = len(ledger)
            # Summaries only: ts / id / state — never the raw JSONL rows.
            runs_rows = [
                {
                    "ts": str(row.get("ts", "")),
                    "session_id": row.get("session_id") or row.get("task_id"),
                    "state": row.get("state") or row.get("outcome"),
                }
                for row in ledger[-20:]
            ]

        schedule_jobs: list[dict] = []
        if scheduler_ is not None:
            try:
                schedule_jobs = [
                    {"name": str(job.get("id")), "next_ts": None, "kind": str(job.get("kind"))}
                    for job in scheduler_.list_jobs()
                ]
            except Exception:  # noqa: BLE001 — report degradation only
                schedule_jobs = []

        report_lines = [
            f"harness materials ({today})",
            f"sessions: {len(session_rows)}",
            *(
                f"  {row['session_id']} {row['state']}{' (archived)' if row['archived'] else ''}"
                for row in session_rows
            ),
            "memory:",
            *(
                (f"  {row['file']}: {row['chars']} chars (budget {row['budget']})" for row in memory_rows)
                if memory_rows
                else ("  (no memory files)",)
            ),
            f"skills: {len(skill_names)} skill(s); INDEX.md {index_chars} chars",
            *(f"  {name}" for name in skill_names),
            f"router: today calls={ledger_calls} fallback={ledger_fallbacks}",
        ]
        if runs_path.is_file():
            report_lines.append(f"runs: {len(runs_rows)} of {runs_total} row(s)")
            report_lines.extend(
                f"  - {row['ts']} {row['session_id'] or '?'} {row['state'] or ''}"
                for row in runs_rows
            )
        # Tasks section (R10): live per-state counts from the TaskStore (the
        # app-local store is used even when no task loop is wired — same
        # data_dir). Counts only: no event/result contents, no gate payloads,
        # no raw gates.jsonl rows (gates NEVER touch /materials). The runs
        # ledger listing above is populated by the taskloop runner rows.
        tasks_by_state = task_counts(task_store)
        tasks_total = sum(tasks_by_state.values())
        if tasks_total:
            by_state = ", ".join(f"{state} {count}" for state, count in tasks_by_state.items())
            report_lines.append(f"tasks: {tasks_total} ({by_state})")
        else:
            report_lines.append("tasks: 0")

        payload = {
            "generated": today,
            "sessions": session_rows,
            "memory": memory_rows,
            "skills": {"index_chars": index_chars, "names": skill_names},
            "router": {"calls": ledger_calls, "fallback": ledger_fallbacks},
            "runs": runs_rows if runs_path.is_file() else None,
            "tasks": {"total": tasks_total, "by_state": tasks_by_state},
            "schedule_jobs": schedule_jobs,
        }
        return "\n".join(report_lines), payload

    @app.get("/materials", dependencies=[Depends(require_auth)])
    async def materials(
        request: Request, output_format: str = Query(default="text", alias="format")
    ) -> Response:
        """7.2 materials report — plain human text by default, JSON with
        ``?format=json``; sizes/counters only, never contents or ledger rows."""
        del request  # present for route symmetry with the other authed routes
        report, payload = _materials_report()
        if output_format == "json":
            return JSONResponse(payload)
        return Response(report, media_type="text/plain")

    return app
