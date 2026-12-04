"""Gateway app tests (TestClient, zero network; TEST_PLAN rows 12/13/15/16).

The router seam is the R5 fake model OBJECT (``tests.mocks.router_model``,
plan R5 REVIEW R-3) injected into ``RouterBrain``; the adapter seam is the
injected :class:`ScriptedAdapter` (FakeAdapter-like object whose ``run(spec)``
returns an async iterator of :class:`StreamEvent`) — exactly the R-3 seams the
plan names for the R6 gateway.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from bob_harness.adapters.base import RunSpec, StreamEvent
from bob_harness.bus import Bus
from bob_harness.config import HarnessConfig, RateLimitConfig
from bob_harness.gateway.app import create_app
from bob_harness.persist import JsonlWriter, read_jsonl
from bob_harness.router import RouterBrain
from bob_harness.scheduler import SchedulerError
from bob_harness.session_manager import SessionManager
from tests.mocks.router_model import make_fake_model

API_KEY = "test-key-123"  # conftest tmp_volume feeds BOB_HARNESS_API_KEY with this
HEADERS = {"X-API-Key": API_KEY}

_MEMORY_SENTINEL = "MEMORY_SENTINEL_XYZ"

# Committed fake SPA bundle (index.html + assets/app-abc.js): make_app serves
# it by default so no test depends on ``scripts/web.sh build`` (task 28).
FAKE_SPA_DIR = Path(__file__).resolve().parent / "fixtures" / "spa"


class ScriptedAdapter:
    """FakeAdapter-like test adapter: replays a fixed ``StreamEvent`` list,
    awaiting ``delay_s`` before each event so tests control stream timing."""

    def __init__(self, events: list[StreamEvent], delay_s: float = 0.15) -> None:
        self._events = events
        self._delay_s = delay_s
        self.specs: list[RunSpec] = []

    async def run(self, spec: RunSpec) -> AsyncIterator[StreamEvent]:
        self.specs.append(spec)
        for event in self._events:
            if self._delay_s:
                await asyncio.sleep(self._delay_s)
            yield event


class _FakeScheduler:
    """Recording fake of the R11 scheduler engine surface: ``list_jobs``,
    ``add_job`` (raises the REAL ``SchedulerError`` on duplicate/unknown
    kind, so the route except clause binds what the fake raises) and
    ``remove_job`` (``KeyError`` on unknown ids, mapped to 404)."""

    def __init__(self) -> None:
        self.jobs: list[dict] = []
        self.added: list[dict] = []
        self.removed: list[str] = []
        self.details: dict[str, dict] = {}

    def list_jobs(self) -> list[dict]:
        return sorted(self.jobs, key=lambda job: job["id"])

    async def add_job(self, spec: dict) -> dict:
        dup = [job for job in self.jobs if job["id"] == spec.get("id")]
        if dup:
            raise SchedulerError("job id already exists")
        if spec.get("kind") not in ("spawn_agent", "run_script", "drop_task"):
            raise SchedulerError("unknown job kind")
        row = {
            "id": str(spec.get("id")),
            "kind": spec.get("kind"),
            "created_ts": "2026-11-13T00:00:00+00:00",
        }
        self.jobs.append(row)
        self.added.append(spec)
        return dict(row)

    def job_detail(self, job_id: str) -> dict:
        """``details[job_id]`` (``KeyError`` on unknown ids, mapped to 404)."""
        return dict(self.details[job_id])

    async def remove_job(self, job_id: str) -> None:
        if job_id not in [job["id"] for job in self.jobs]:
            raise KeyError(job_id)
        self.removed.append(job_id)
        self.jobs = [job for job in self.jobs if job["id"] != job_id]


def make_app(
    cfg: HarnessConfig,
    *,
    outputs: list | None = None,
    events: list[StreamEvent] | None = None,
    adapters: object = None,
    rate_limit: RateLimitConfig | None = None,
    delay_s: float = 0.15,
    scheduler_: object | None = None,
    taskloop_: object | None = None,
    spa_dir: Path | None = FAKE_SPA_DIR,
) -> tuple:
    """Fresh app per test: fake router model + a scripted adapter behind the
    R-3 seams (never a real provider/model call); ``scheduler_`` wires the
    R11 schedule routes when given, ``taskloop_`` the task-answer route.
    ``spa_dir`` defaults to the committed
    fake SPA bundle; ``None`` serves the real build dir."""
    if rate_limit is not None:
        cfg = cfg.model_copy(update={"rate_limit": rate_limit})
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    model_outputs = outputs if outputs is not None else [
        {"agent": "opencode", "task_title": "demo task"}
    ]
    brain = RouterBrain(cfg, model=make_fake_model(model_outputs))
    adapter = ScriptedAdapter(
        events
        if events is not None
        else [
            StreamEvent(kind="chunk", text="a"),
            StreamEvent(kind="chunk", text="b"),
            StreamEvent(kind="final", final_text="done"),
        ],
        delay_s=delay_s,
    )
    if adapters is None:
        adapters = {"opencode": adapter, "hermes": adapter}
    app = create_app(
        cfg, bus, manager, router_brain=brain, adapters=adapters, scheduler_=scheduler_,
        taskloop_=taskloop_, spa_dir=spa_dir,
    )
    return app, adapter, bus, manager


def parse_sse(lines: list[str]) -> list[dict]:
    """Parse SSE wire lines into event dicts (field order irrelevant)."""
    events: list[dict] = []
    current: dict[str, str] = {}
    for line in lines:
        if not line.strip():
            if current:
                events.append(current)
                current = {}
            continue
        key, _, value = line.partition(": ")
        current[key] = value
    if current:
        events.append(current)
    return events


def read_until_final(stream_response) -> list[str]:
    """SSE lines through (and including) the ``reply.final`` data line."""
    lines: list[str] = []
    it = stream_response.iter_lines()
    seen_final_event = False
    for line in it:
        lines.append(line)
        if "event: reply.final" in line:
            seen_final_event = True
        elif seen_final_event and line.startswith("data: "):
            break
    return lines


def transcript_records(cfg: HarnessConfig, session_id: str) -> list[dict]:
    return read_jsonl(Path(cfg.storage.data_dir) / "sessions" / session_id / "transcript.jsonl")


def wait_idle(client: TestClient, session_id: str, timeout_s: float = 6.0) -> str:
    deadline = time.monotonic() + timeout_s
    state = ""
    while time.monotonic() < deadline:
        state = client.get(f"/api/session/{session_id}", headers=HEADERS).json().get("state")
        if state == "idle":
            break
        time.sleep(0.05)
    return state


# ----------------------------------------------------------------------
# Auth matrix (row 12)
# ----------------------------------------------------------------------
def test_healthz_open(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        response = client.get("/healthz")
        assert response.status_code == 200
        assert response.json() == {"ok": True}  # no version echo, no extra fields


def test_auth_matrix(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        response = client.get("/api/sessions")
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "APIKey"
        wrong = client.get("/api/sessions", headers={"X-API-Key": "wrong-key"})
        assert wrong.status_code == 401
        okay = client.get("/api/sessions", headers=HEADERS)
        assert okay.status_code == 200
        assert okay.json() == []
        # Task 25: the chat page is auth-only; a wrong key is sent to /login.
        page = client.get("/", headers={"X-API-Key": "wrong-key"}, follow_redirects=False)
        assert page.status_code == 303
        assert page.headers["location"] == "/login"
        okay_page = client.get("/", headers=HEADERS, follow_redirects=False)
        assert okay_page.status_code == 200
        assert okay_page.headers["content-type"].startswith("text/html")


def test_login_cookie_flow(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        bad = client.post("/api/login", json={"api_key": "not-the-key"})
        assert bad.status_code == 401
        good = client.post("/api/login", json={"api_key": API_KEY})
        assert good.status_code == 200
        assert good.json() == {"ok": True}
        set_cookie = good.headers["set-cookie"].lower()
        assert "httponly" in set_cookie and "samesite=lax" in set_cookie
        cookie = client.cookies.get("bob_harness_session")
        assert cookie
        assert API_KEY not in cookie  # the cookie NEVER carries the raw key
        via_cookie = client.get("/api/sessions")  # cookie only, no header
        assert via_cookie.status_code == 200
        via_form = client.post("/api/login", data={"api_key": API_KEY})
        assert via_form.status_code == 200


def test_not_found_not_403(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        assert client.get("/api/session/ZZZZZZZZ", headers=HEADERS).status_code == 404
        assert client.get("/api/session/..%2f..%2fetc", headers=HEADERS).status_code == 404
        assert client.get("/api/session/" + "q" * 200, headers=HEADERS).status_code == 404
        assert client.get("/api/chat/stream?session_id=short", headers=HEADERS).status_code == 404
        assert (
            client.post(
                "/api/chat", json={"text": "hi", "session_id": "NOPE"}, headers=HEADERS
            ).status_code
            == 404
        )


def test_rate_limit_login_burst(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg, rate_limit=RateLimitConfig(per_minute=3, stream_per_minute=600))
    with TestClient(app) as client:
        codes = [
            client.post("/api/login", json={"api_key": "nope"}).status_code for _ in range(4)
        ]
        assert codes[:3] == [401, 401, 401]
        assert codes[3] == 429


# ----------------------------------------------------------------------
# SSE order + heartbeat + transcript fidelity (rows 15/16)
# ----------------------------------------------------------------------
def test_sse_order_and_heartbeat(tmp_volume: Path, cfg: HarnessConfig) -> None:
    events = [
        StreamEvent(kind="started"),
        StreamEvent(kind="chunk", text="a"),
        StreamEvent(kind="chunk", text="b"),
        StreamEvent(kind="final", final_text="done"),
    ]
    app, *_ = make_app(cfg, outputs=[{"agent": "opencode", "task_title": "fix things"}],
                       events=events, delay_s=0.15)
    with TestClient(app) as client:
        first = client.post("/api/chat", json={"text": "fix the bug"}, headers=HEADERS)
        assert first.status_code == 200
        session_id = first.json()["session_id"]
        assert wait_idle(client, session_id) == "idle"
        url = f"/api/chat/stream?session_id={session_id}&heartbeat_s=0.2"
        with client.stream("GET", url, headers=HEADERS) as response:
            time.sleep(0.3)  # the sink must subscribe before the next turn
            second = client.post(
                "/api/chat",
                json={"text": "implement the fix", "session_id": session_id},
                headers=HEADERS,
            )
            assert second.status_code == 200
            lines: list[str] = []
            it = response.iter_lines()
            for line in it:
                lines.append(line)
                if "reply.final" in line:
                    break
            for _ in range(6):  # keep reading: a heartbeat lands within ~2x window
                try:
                    lines.append(next(it))
                except StopIteration:  # pragma: no cover — the stream stays open
                    break
                if "heartbeat" in lines[-1]:
                    break
        events_seen = parse_sse(lines)
        interesting = [
            (event["event"], json.loads(event["data"]))
            for event in events_seen
            if event.get("event") in ("reply.chunk", "reply.final")
        ]
        assert [name for name, _payload in interesting] == [
            "reply.chunk",
            "reply.chunk",
            "reply.chunk",
            "reply.final",
        ]
        router_chunk = interesting[0][1]
        assert router_chunk["source"] == "router" and router_chunk["seq"] == 0
        assert "[routed to opencode]" in router_chunk["text"]
        chunks = interesting[1:3]
        assert [payload["text"] for _event, payload in chunks] == ["a", "b"]
        assert [payload["seq"] for _event, payload in chunks] == [1, 2]
        assert [payload["source"] for _event, payload in chunks] == ["agent", "agent"]
        assert interesting[3][1]["text"] == "done"
        assert "failed" not in interesting[3][1]["meta"]
        assert any("heartbeat" in line for line in lines)


def test_round_trip_bus_transcript_mapping(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, _adapter, _bus, _manager = make_app(cfg, delay_s=0.2)
    with TestClient(app) as client:
        response = client.post("/api/chat", json={"text": "refactor the parser"}, headers=HEADERS)
        assert response.status_code == 200
        body = response.json()
        assert set(body) == {"session_id", "state", "route", "fallback"}
        session_id = body["session_id"]
        assert body["route"]["agent"] == "opencode"
        url = f"/api/chat/stream?session_id={session_id}&heartbeat_s=15"
        with client.stream("GET", url, headers=HEADERS) as stream:
            lines = read_until_final(stream)
            events_seen = parse_sse(lines)
        chunk_texts = [
            json.loads(event["data"])["text"]
            for event in events_seen
            if event.get("event") == "reply.chunk"
        ]
        finals = [
            json.loads(event["data"]) for event in events_seen if event.get("event") == "reply.final"
        ]
        assert chunk_texts == ["a", "b"]
        assert finals and finals[0]["text"] == "done"
        records = transcript_records(cfg, session_id)
        chunks = [record for record in records if record.get("kind") == "agent_chunk"]
        assert [record["data"]["text"] for record in chunks] == ["a", "b"]
        assert [record["data"]["seq"] for record in chunks] == [1, 2]
        final_records = [record for record in records if record.get("kind") == "agent_final"]
        assert final_records and final_records[-1]["data"]["text"] == "done"
        assert any(record.get("kind") == "router" for record in records)
        assert any(
            record.get("kind") == "user" and record["data"]["text"] == "refactor the parser"
            for record in records
        )


def test_chat_form_encoded(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        response = client.post("/api/chat", data={"text": "hello via a form post"},
                               headers=HEADERS)
        assert response.status_code == 200
        assert response.json()["route"]["agent"] == "opencode"


def test_chat_validation_and_guard(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        guard = client.post("/api/chat", json={"text": "x", "session_id": "bad id!"}, headers=HEADERS)
        assert guard.status_code == 404
        assert client.post("/api/chat", json={"text": ""}, headers=HEADERS).status_code == 422
        assert client.post("/api/chat", json={"text": "   "}, headers=HEADERS).status_code == 422
        assert client.post("/api/chat", json={}, headers=HEADERS).status_code == 422


# ----------------------------------------------------------------------
# Fallback banner (m4b web half, 7.3)
# ----------------------------------------------------------------------
def test_fallback_banner_marker(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(
        cfg,
        outputs=["garbage-not-json"],  # every schema call fails -> keyword fallback
        events=[
            StreamEvent(kind="chunk", text="note one"),
            StreamEvent(kind="final", final_text="fallback final"),
        ],
        delay_s=0.1,
    )
    with TestClient(app) as client:
        first = client.post("/api/chat", json={"text": "deploy the server"}, headers=HEADERS)
        assert first.status_code == 200
        session_id = first.json()["session_id"]
        assert wait_idle(client, session_id) == "idle"
        url = f"/api/chat/stream?session_id={session_id}&heartbeat_s=0.2"
        with client.stream("GET", url, headers=HEADERS) as stream:
            time.sleep(0.3)
            second = client.post(
                "/api/chat",
                json={"text": "deploy again", "session_id": session_id},
                headers=HEADERS,
            )
            assert second.status_code == 200
            lines: list[str] = []
            for line in stream.iter_lines():
                lines.append(line)
                if "reply.final" in line:
                    break
            events_seen = parse_sse(lines)
        system_chunks = [
            json.loads(event["data"])
            for event in events_seen
            if event.get("event") == "reply.chunk"
            and json.loads(event["data"]).get("source") == "system"
        ]
        assert system_chunks
        assert "routed by fallback rules" in system_chunks[0]["text"]
        records = transcript_records(cfg, session_id)
        banners = [
            record
            for record in records
            if record.get("kind") == "system"
            and "routed by fallback" in str((record.get("data") or {}).get("note", ""))
        ]
        assert len(banners) >= 2  # the R5 ledger-backed transcript banner, both turns


def test_chat_json_answer_carries_fallback_flag(tmp_volume: Path, cfg: HarnessConfig) -> None:
    # The web UI sources the fallback notice from the POST answer's JSON
    # "fallback" flag, like the route line.
    final = [StreamEvent(kind="final", final_text="ok")]
    app, *_ = make_app(cfg, outputs=["garbage-not-json"], events=final, delay_s=0)
    with TestClient(app) as client:
        fell_back = client.post("/api/chat", json={"text": "deploy the server"}, headers=HEADERS)
        assert fell_back.status_code == 200
        assert fell_back.json()["fallback"] is True
    app, *_ = make_app(cfg, events=final, delay_s=0)
    with TestClient(app) as client:
        normal = client.post("/api/chat", json={"text": "refactor"}, headers=HEADERS)
        assert normal.status_code == 200
        assert normal.json()["fallback"] is False


# ----------------------------------------------------------------------
# Handoff proxy
# ----------------------------------------------------------------------
def test_handoff_creates_child_and_runs(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, _adapter, _bus, _manager = make_app(cfg)
    with TestClient(app) as client:
        parent = client.post("/api/chat", json={"text": "start the work"}, headers=HEADERS)
        parent_id = parent.json()["session_id"]
        handoff_text = "```HANDOFF\nAGENT: opencode\nPROMPT: finish the follow-up\n```"
        child_resp = client.post(
            "/api/handoff", json={"session_id": parent_id, "text": handoff_text}, headers=HEADERS
        )
        assert child_resp.status_code == 200
        child = child_resp.json()
        assert child["parent_session"] == parent_id
        child_id = child["session_id"]
        assert child_id != parent_id
        assert wait_idle(client, child_id) == "idle"
        child_records = transcript_records(cfg, child_id)
        assert any(record.get("kind") == "session_link" for record in child_records)
        assert any(
            record.get("kind") == "agent_final" and record["data"]["text"] == "done"
            for record in child_records
        )
        invalid = client.post(
            "/api/handoff", json={"session_id": parent_id, "text": "no fence here"}, headers=HEADERS
        )
        assert invalid.status_code == 422


# ----------------------------------------------------------------------
# Task 22: hermes profile + opencode workdir on the interactive paths
# ----------------------------------------------------------------------
def test_chat_runspec_hermes_profile(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, adapter, _bus, _manager = make_app(
        cfg,
        outputs=[{"agent": "hermes", "profile": "researcher", "task_title": "Research"}],
        delay_s=0.01,
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/chat", json={"text": "deep research topic"}, headers=HEADERS
        )
        assert resp.status_code == 200
        wait_idle(client, resp.json()["session_id"])
    assert adapter.specs and adapter.specs[0].profile == "researcher"


def test_chat_runspec_hermes_profile_default(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, adapter, _bus, _manager = make_app(
        cfg, outputs=[{"agent": "hermes", "task_title": "t"}], delay_s=0.01
    )
    with TestClient(app) as client:
        resp = client.post("/api/chat", json={"text": "hello there"}, headers=HEADERS)
        assert resp.status_code == 200
        wait_idle(client, resp.json()["session_id"])
    assert adapter.specs and adapter.specs[0].profile == "simple"


def test_chat_runspec_opencode_workdir(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, adapter, _bus, _manager = make_app(cfg, delay_s=0.01)
    with TestClient(app) as client:
        resp = client.post("/api/chat", json={"text": "refactor the parser"}, headers=HEADERS)
        assert resp.status_code == 200
        wait_idle(client, resp.json()["session_id"])
    assert adapter.specs, "opencode run never captured a RunSpec"
    workdir = adapter.specs[0].workdir
    assert workdir is not None
    assert workdir.startswith(cfg.agents.opencode.workdir_root + "/bob-harness-sessions/")
    # the adapter's own validator must accept it (nested under the root)
    assert re.compile(re.escape(cfg.agents.opencode.workdir_root) + "/").match(workdir)


def test_handoff_runspec_hermes_profile(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, adapter, _bus, _manager = make_app(
        cfg,
        outputs=[{"agent": "hermes", "profile": "researcher", "task_title": "Research"}],
        delay_s=0.01,
    )
    with TestClient(app) as client:
        parent = client.post("/api/chat", json={"text": "start the work"}, headers=HEADERS)
        parent_id = parent.json()["session_id"]
        wait_idle(client, parent_id)
        handoff_text = "```HANDOFF\nAGENT: hermes\nPROMPT: continue the research\n```"
        child_resp = client.post(
            "/api/handoff", json={"session_id": parent_id, "text": handoff_text}, headers=HEADERS
        )
        assert child_resp.status_code == 200
        wait_idle(client, child_resp.json()["session_id"])
    assert adapter.specs and adapter.specs[-1].profile == "researcher"


def test_handoff_research_wording_keeps_llm_route(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """Handoff children never run pipelines: a research-worded prompt keeps
    the LLM's agent/profile instead of being forced onto hermes/researcher."""
    app, adapter, _bus, _manager = make_app(
        cfg,
        outputs=[{"agent": "opencode", "task_title": "Research"}],
        delay_s=0.01,
    )
    with TestClient(app) as client:
        parent = client.post("/api/chat", json={"text": "start the work"}, headers=HEADERS)
        parent_id = parent.json()["session_id"]
        wait_idle(client, parent_id)
        handoff_text = (
            "```HANDOFF\nAGENT: opencode\n"
            "PROMPT: research the news and save the report as md file\n```"
        )
        child_resp = client.post(
            "/api/handoff", json={"session_id": parent_id, "text": handoff_text}, headers=HEADERS
        )
        assert child_resp.status_code == 200
        route = child_resp.json()["route"]
        wait_idle(client, child_resp.json()["session_id"])
    assert (route["agent"], route["profile"], route["pipeline"]) == ("opencode", None, None)
    assert adapter.specs[-1].workdir is not None  # ran as opencode


# ----------------------------------------------------------------------
# Never-exposed negatives (row 12)
# ----------------------------------------------------------------------
def _write_negatives(cfg: HarnessConfig) -> tuple[str, str]:
    memory_dir = Path(cfg.storage.data_dir) / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    first30 = "SECRET-DIGEST-HEAD-ZER0"
    content = first30 + f" plus {_MEMORY_SENTINEL} body that must never be served"
    (memory_dir / "MEMORY.md").write_text(content, encoding="utf-8")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    row = {
        "ts": f"{today}T10:00:00Z",
        "kind": "route",
        "agent": "opencode",
        "session_id": None,
        "fallback": False,
        "confidence": None,
        "latency_ms": 5,
        "model": "fake-router",
    }
    JsonlWriter(Path(cfg.storage.data_dir) / "state" / "router_ledger.jsonl").append(row)
    return first30, content


def test_never_exposed_negatives(tmp_volume: Path, cfg: HarnessConfig) -> None:
    first30, content = _write_negatives(cfg)
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        chat = client.post("/api/chat", json={"text": "please summarize"}, headers=HEADERS)
        assert chat.status_code == 200
        session_id = chat.json()["session_id"]
        materials = client.get("/materials", headers=HEADERS).text
        sessions = json.dumps(client.get("/api/sessions", headers=HEADERS).json())
        transcript = json.dumps(client.get(f"/api/session/{session_id}", headers=HEADERS).json())
        chat_body = json.dumps(chat.json())
        for body in (materials, sessions, transcript, chat_body):
            assert _MEMORY_SENTINEL not in body
            assert first30 not in body
            assert API_KEY not in body
            assert "DISCORD_BOT_TOKEN" not in body
        # the materials report carries the SIZE but never the CONTENT
        assert f"MEMORY.md: {len(content)} chars" in materials
        assert '{"ts"' not in materials  # no raw router-ledger rows
        assert "/app/projects" not in materials


# ----------------------------------------------------------------------
# Materials shape (row 12/13)
# ----------------------------------------------------------------------
def test_materials_shape(tmp_volume: Path, cfg: HarnessConfig) -> None:
    memory_dir = Path(cfg.storage.data_dir) / "memory"
    memory_dir.mkdir(parents=True, exist_ok=True)
    mem_content = "plain-memory-body"  # 17 ascii chars == the byte size
    (memory_dir / "MEMORY.md").write_text(mem_content, encoding="utf-8")
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    row = {
        "ts": f"{today}T10:00:00Z",
        "kind": "route",
        "agent": "hermes",
        "session_id": None,
        "fallback": True,
        "confidence": None,
        "latency_ms": 7,
        "model": "fake-router",
    }
    JsonlWriter(Path(cfg.storage.data_dir) / "state" / "router_ledger.jsonl").append(row)
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        response = client.get("/materials", headers=HEADERS)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        text = response.text
        for heading in ("sessions:", "memory:", "skills:", "tasks:"):
            assert heading in text
        assert f"MEMORY.md: {len(mem_content)} chars" in text
        assert "tasks: 0" in text  # live render: the fixture creates no tasks
        assert "runs:" not in text  # the runs ledger lands with R9/R10
        payload = client.get("/materials?format=json", headers=HEADERS).json()
        assert payload["memory"][0]["chars"] == len(mem_content)
        assert payload["router"] == {"calls": 1, "fallback": 1}


# ----------------------------------------------------------------------
# Old htmx asset (removed with the task 28 SPA)
# ----------------------------------------------------------------------
def test_static_htmx_removed(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        assert client.get("/static/htmx.min.js").status_code == 404


# ----------------------------------------------------------------------
# Stream parameter edges
# ----------------------------------------------------------------------
def test_stream_heartbeat_validation(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        chat = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS)
        session_id = chat.json()["session_id"]
        bad = client.get(
            f"/api/chat/stream?session_id={session_id}&heartbeat_s=0",
            headers=HEADERS,
        )
        assert bad.status_code == 422
        big = client.get(
            f"/api/chat/stream?session_id={session_id}&heartbeat_s=120",
            headers=HEADERS,
        )
        assert big.status_code == 422


def test_stream_resume_filter(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg, delay_s=0.15)
    with TestClient(app) as client:
        chat = client.post("/api/chat", json={"text": "hello again"}, headers=HEADERS)
        session_id = chat.json()["session_id"]
        assert wait_idle(client, session_id) == "idle"
        url = f"/api/chat/stream?session_id={session_id}&seq=1&heartbeat_s=0.2"
        with client.stream("GET", url, headers=HEADERS) as stream:
            time.sleep(0.3)
            second = client.post(
                "/api/chat",
                json={"text": "one more code fix", "session_id": session_id},
                headers=HEADERS,
            )
            assert second.status_code == 200
            lines: list[str] = []
            it = stream.iter_lines()
            for line in it:
                lines.append(line)
                if "reply.final" in line:
                    break
            for _ in range(2):  # pull the final's data line (the loop broke on its event line)
                try:
                    lines.append(next(it))
                except StopIteration:  # pragma: no cover — the stream stays open
                    break
        events_seen = parse_sse(lines)
        interesting = [
            (event["event"], json.loads(event["data"]))
            for event in events_seen
            if event.get("event") in ("reply.chunk", "reply.final")
        ]
        # resume cursor seq=1: the router chunk (seq 0) and chunk a (seq 1) are
        # dropped on this connection; only later events arrive.
        agent_chunks = [payload for name, payload in interesting if name == "reply.chunk"]
        assert [payload["seq"] for payload in agent_chunks] == [2]
        assert agent_chunks[0]["text"] == "b"
        assert any(name == "reply.final" for name, _payload in interesting)


# ----------------------------------------------------------------------
# Schedule routes (R11 WP3)
# ----------------------------------------------------------------------
def test_schedule_routes_503_when_not_wired(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)  # no scheduler wired (the default)
    with TestClient(app) as client:
        listed = client.get("/api/schedule", headers=HEADERS)
        assert listed.status_code == 503
        assert listed.json() == {"detail": "scheduler not wired"}
        spec = {
            "id": "AAAAAAAA",
            "kind": "drop_task",
            "schedule": {"type": "interval", "seconds": 60},
            "description": "tick",
        }
        created = client.post("/api/schedule", json=spec, headers=HEADERS)
        assert created.status_code == 503
        assert created.json() == {"detail": "scheduler not wired"}
        deleted = client.delete("/api/schedule/AAAAAAAA", headers=HEADERS)
        assert deleted.status_code == 503
        assert deleted.json() == {"detail": "scheduler not wired"}


def test_schedule_get_lists_jobs(tmp_volume: Path, cfg: HarnessConfig) -> None:
    fake = _FakeScheduler()
    fake.jobs = [
        {"id": "BBBBBBBB", "kind": "run_script", "created_ts": "2026-11-13T00:00:01+00:00"},
        {"id": "AAAAAAAA", "kind": "spawn_agent", "created_ts": "2026-11-13T00:00:00+00:00"},
    ]
    app, *_ = make_app(cfg, scheduler_=fake)
    with TestClient(app) as client:
        response = client.get("/api/schedule", headers=HEADERS)
        assert response.status_code == 200
        jobs = response.json()["jobs"]
        assert [job["id"] for job in jobs] == ["AAAAAAAA", "BBBBBBBB"]  # sorted by id
        for job in jobs:
            # the safe projection rows ONLY: no schedule payloads, no raw specs
            assert set(job) == {"id", "kind", "created_ts"}


def test_fake_scheduler_job_detail_via_route(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """The e2e fixture seam: ``_FakeScheduler.details`` feeds the detail route."""
    fake = _FakeScheduler()
    fake.jobs = [{"id": "daily-report", "kind": "spawn_agent", "created_ts": "2026-11-13T00:00:00+00:00"}]
    fake.details = {"daily-report": {"id": "daily-report", "schedule": {"type": "cron", "expr": "0 0 9 * * *"}}}
    app, *_ = make_app(cfg, scheduler_=fake)
    with TestClient(app) as client:
        assert client.get("/api/schedule/daily-report", headers=HEADERS).json()["schedule"]["expr"] == "0 0 9 * * *"
        assert client.get("/api/schedule/nope", headers=HEADERS).status_code == 404


def test_make_app_taskloop_seam(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """``make_app(taskloop_=...)`` wires ``POST /api/tasks/answer`` (no 503)."""
    unwired, *_ = make_app(cfg)
    wired, *_ = make_app(cfg, taskloop_=object())
    with TestClient(unwired) as client:
        assert client.post("/api/tasks/answer/AAAAAAAA", json={"text": "x"}, headers=HEADERS).status_code == 503
    with TestClient(wired) as client:
        assert client.post("/api/tasks/answer/AAAAAAAA", json={"text": "x"}, headers=HEADERS).status_code == 404


def test_schedule_create_roundtrip(tmp_volume: Path, cfg: HarnessConfig) -> None:
    fake = _FakeScheduler()
    app, *_ = make_app(cfg, scheduler_=fake)
    spec = {
        "id": "AAAAAAAA",
        "kind": "drop_task",
        "schedule": {"type": "interval", "seconds": 60},
        "description": "drop a tick task",
    }
    with TestClient(app) as client:
        response = client.post("/api/schedule", json=spec, headers=HEADERS)
        assert response.status_code == 201
        body = response.json()
        assert body["ok"] is True
        assert body["job"] == {
            "id": "AAAAAAAA",
            "kind": "drop_task",
            "created_ts": "2026-11-13T00:00:00+00:00",
        }
        assert fake.added == [spec]
        listed = client.get("/api/schedule", headers=HEADERS).json()
        assert listed["jobs"] == [body["job"]]


def test_schedule_create_invalid_body_422(tmp_volume: Path, cfg: HarnessConfig) -> None:
    fake = _FakeScheduler()
    app, *_ = make_app(cfg, scheduler_=fake)
    with TestClient(app) as client:
        raw = client.post("/api/schedule", content=b"not-json{{", headers=HEADERS)
        assert raw.status_code == 422
        assert raw.json()["detail"] == "invalid schedule body"
        unknown = client.post(
            "/api/schedule",
            json={
                "id": "AAAAAAAA",
                "kind": "teleport",
                "schedule": {"type": "interval", "seconds": 60},
            },
            headers=HEADERS,
        )
        assert unknown.status_code == 422
        assert "unknown job kind" in unknown.json()["detail"]


def test_schedule_create_duplicate_409(tmp_volume: Path, cfg: HarnessConfig) -> None:
    fake = _FakeScheduler()
    app, *_ = make_app(cfg, scheduler_=fake)
    spec = {
        "id": "AAAAAAAA",
        "kind": "run_script",
        "schedule": {"type": "at", "iso": "+60s"},
        "argv": ["echo", "tick"],
    }
    with TestClient(app) as client:
        assert client.post("/api/schedule", json=spec, headers=HEADERS).status_code == 201
        dupe = client.post("/api/schedule", json=spec, headers=HEADERS)
        assert dupe.status_code == 409
        assert "already exists" in dupe.json()["detail"]
        assert len(fake.added) == 1  # the duplicate never reached the engine


def test_schedule_delete_roundtrip_404_unknown_badid(tmp_volume: Path, cfg: HarnessConfig) -> None:
    fake = _FakeScheduler()
    app, *_ = make_app(cfg, scheduler_=fake)
    spec = {
        "id": "AAAAAAAA",
        "kind": "drop_task",
        "schedule": {"type": "at", "iso": "+60s"},
        "description": "one-shot",
    }
    with TestClient(app) as client:
        assert client.post("/api/schedule", json=spec, headers=HEADERS).status_code == 201
        deleted = client.delete("/api/schedule/AAAAAAAA", headers=HEADERS)
        assert deleted.status_code == 200
        assert deleted.json() == {"ok": True, "job_id": "AAAAAAAA"}
        assert fake.removed == ["AAAAAAAA"]
        unknown = client.delete("/api/schedule/BBBBBBBB", headers=HEADERS)
        assert unknown.status_code == 404
        assert unknown.json()["detail"] == "unknown job id"
        malformed = client.delete("/api/schedule/abc", headers=HEADERS)
        assert malformed.status_code == 404  # never 403: the guard misses are 404 too


def test_schedule_delete_requires_auth(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg, scheduler_=_FakeScheduler())
    with TestClient(app) as client:
        response = client.delete("/api/schedule/AAAAAAAA")
        assert response.status_code == 401
        assert response.headers.get("www-authenticate") == "APIKey"


def test_materials_includes_scheduler_section(tmp_volume: Path, cfg: HarnessConfig) -> None:
    fake = _FakeScheduler()
    fake.jobs = [
        {"id": "AAAAAAAA", "kind": "drop_task", "created_ts": "2026-11-13T00:00:00+00:00"}
    ]
    app, *_ = make_app(cfg, scheduler_=fake)
    with TestClient(app) as client:
        payload = client.get("/materials?format=json", headers=HEADERS).json()
        assert payload["schedule_jobs"] == [
            {"name": "AAAAAAAA", "next_ts": None, "kind": "drop_task"}
        ]
        text = client.get("/materials", headers=HEADERS).text
        assert "schedule_jobs" not in text  # the text rendering stays untouched


def test_materials_scheduler_section_absent_when_none(tmp_volume: Path, cfg: HarnessConfig) -> None:
    app, *_ = make_app(cfg)  # scheduler not wired
    with TestClient(app) as client:
        payload = client.get("/materials?format=json", headers=HEADERS).json()
        assert payload["schedule_jobs"] == []  # the key ALWAYS exists, empty list


# ----------------------------------------------------------------------
# Harness commands (UI improvement 2): dispatched before any routing
# ----------------------------------------------------------------------
def _ledger_rows(cfg: HarnessConfig) -> str:
    ledger = Path(cfg.storage.data_dir) / "state" / "router_ledger.jsonl"
    return ledger.read_text(encoding="utf-8") if ledger.exists() else ""


def _session_dirs(manager: SessionManager) -> list[Path]:
    root = manager.sessions_root
    return sorted(path for path in root.iterdir() if path.is_dir()) if root.exists() else []


def test_chat_command_never_routes(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        response = client.post("/api/chat", json={"text": "/sessions"}, headers=HEADERS)
        assert response.status_code == 200
        body = response.json()
        assert body["command"] == "sessions" and body["ok"] is True
        assert body["text"] == "no sessions yet"
        assert body["session_id"] is None and body["new_session"] is False
        assert body["data"] == {"sessions": []}
    assert adapter.specs == []  # no agent run
    assert _session_dirs(manager) == []  # no session created
    assert _ledger_rows(cfg) == ""  # router never called


def test_chat_unknown_command_not_routed(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        response = client.post("/api/chat", json={"text": "/foo"}, headers=HEADERS)
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is False and body["command"] == "foo"
        assert "unknown command /foo" in body["text"]
    assert adapter.specs == []
    assert _session_dirs(manager) == []
    assert _ledger_rows(cfg) == ""


def test_chat_path_text_is_routed(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, _manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        response = client.post("/api/chat", json={"text": "/etc/hosts what"}, headers=HEADERS)
        assert response.status_code == 200
        body = response.json()
        assert "command" not in body and body["route"]["agent"] == "opencode"
        assert wait_idle(client, body["session_id"]) == "idle"
    assert len(adapter.specs) == 1


def test_chat_session_command_resumes(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    events = [
        StreamEvent(kind="chunk", text="a"),
        StreamEvent(kind="final", final_text="done", session_ref="ref-xyz"),
    ]
    app, adapter, _bus, manager = make_app(cfg, events=events, delay_s=0)
    with TestClient(app) as client:
        first = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()
        sid = first["session_id"]
        assert wait_idle(client, sid) == "idle"
        assert len(adapter.specs) == 1

        response = client.post(
            "/api/chat", json={"text": f'/session "{sid.lower()}"'}, headers=HEADERS
        )
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True and body["command"] == "session"
        assert body["session_id"] == sid
        assert body["text"].startswith(f"resumed session {sid}")
        assert [event["kind"] for event in body["data"]["events"]] == [
            "user",
            "router",
            "agent_final",
        ]
        assert len(adapter.specs) == 1  # the command started no run

        again = client.post(
            "/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS
        ).json()
        assert again["session_id"] == sid
        assert wait_idle(client, sid) == "idle"
    assert len(adapter.specs) == 2
    assert adapter.specs[-1].resume_ref == "ref-xyz"
    assert [path.name for path in _session_dirs(manager)] == [sid]


def test_chat_command_answers_json_even_for_hx_request(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """Task 28: the htmx fragments are gone; ``POST /api/chat`` answers JSON
    whatever the request headers (the SPA, Discord and CLI never used them)."""
    del tmp_volume
    app, adapter, _bus, _manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        hx = {**HEADERS, "HX-Request": "true"}
        response = client.post("/api/chat", data={"text": "/sessions"}, headers=hx)
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("application/json")
        body = response.json()
        assert body["command"] == "sessions" and body["ok"] is True
        assert body["new_session"] is False
        assert body["text"] == "no sessions yet"

        new = client.post("/api/chat", data={"text": "/new"}, headers=hx).json()
        assert new["new_session"] is True and new["session_id"] is None

        unknown = client.post("/api/chat", data={"text": "/<b>x"}, headers=hx)
        # not command-shaped ("<" ends the name) -> routed normally
        assert unknown.headers["content-type"].startswith("application/json")
        assert unknown.json()["route"]["agent"] == "opencode"

        bad = client.post("/api/chat", data={"text": "/session <script>"}, headers=hx).json()
        assert bad["ok"] is False
    assert len(adapter.specs) == 1


def test_tasks_list_answers_json_even_for_hx_request(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """Task 28: the htmx tasks-pane fragment is gone; JSON rows only."""
    from bob_harness.tasks import TaskDir, TaskStore

    del tmp_volume
    store = TaskStore(cfg)
    task_id = store.create_inbox_task("plain created chore", origin="user")
    TaskDir.birth(store.move_from_inbox(task_id), cfg, origin="user")
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/tasks", headers={**HEADERS, "HX-Request": "true"})
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("application/json")
        rows = resp.json()
        assert rows[0]["id"] == task_id and rows[0]["depth"] == 0


def test_chat_command_malformed_session_id_404(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, _manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        response = client.post(
            "/api/chat", json={"text": "/sessions", "session_id": "bad id!"}, headers=HEADERS
        )
        assert response.status_code == 404
    assert adapter.specs == []


def test_chat_command_registry_injectable(tmp_volume: Path, cfg: HarnessConfig) -> None:
    from bob_harness.commands import CommandRegistry, CommandResult

    del tmp_volume
    seen: list[tuple[str, str | None, str]] = []

    async def _ping(ctx, args: str) -> CommandResult:
        seen.append((ctx.surface, ctx.current_session_id, args))
        return CommandResult(text="pong")

    registry = CommandRegistry()
    registry.register("ping", _ping, usage="/ping", summary="ping")
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    brain = RouterBrain(cfg, model=make_fake_model([{"agent": "opencode", "task_title": "t"}]))
    adapter = ScriptedAdapter([StreamEvent(kind="final", final_text="done")], delay_s=0)
    app = create_app(
        cfg, bus, manager, router_brain=brain, adapters={"opencode": adapter},
        commands_=registry,
    )
    with TestClient(app) as client:
        body = client.post(
            "/api/chat", json={"text": "/ping hi", "session_id": "ABCDEFGH"}, headers=HEADERS
        ).json()
        assert body["text"] == "pong" and body["command"] == "ping"
        assert body["session_id"] == "ABCDEFGH"
        assert client.post("/api/chat", json={"text": "/sessions"}, headers=HEADERS).json()[
            "ok"
        ] is False  # only the injected registry is consulted
    assert seen == [("web", "ABCDEFGH", "hi")]
    assert adapter.specs == []


def _wait_for(predicate, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _state(client: TestClient, sid: str) -> str:
    return client.get(f"/api/session/{sid}", headers=HEADERS).json().get("state", "")


def test_chat_session_command_resumes_busy_target(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, _manager = make_app(cfg, delay_s=0.5)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert _wait_for(lambda: _state(client, sid) == "agent_running")
        body = client.post("/api/chat", json={"text": f"/session {sid}"}, headers=HEADERS).json()
        assert body["ok"] is True and body["command"] == "session"
        assert body["session_id"] == sid
        assert body["data"]["state"] in {"routing", "agent_running", "relaying"}
        if body["data"]["state"] == "agent_running":
            assert body["data"]["run"]["agent"] == "opencode"
        form = client.post("/api/chat", data={"text": f"/session {sid}"}, headers=HEADERS).json()
        assert form["ok"] is True and form["session_id"] == sid
        detail = client.get(f"/api/session/{sid}", headers=HEADERS).json()
        assert "user" in [event["kind"] for event in detail["events"]]
        assert detail["run"] is not None and detail["run"]["agent"] == "opencode"
        rows = {row["session_id"]: row for row in client.get("/api/sessions", headers=HEADERS).json()}
        assert rows[sid]["running"] is True and rows[sid]["stoppable"] is True
        assert wait_idle(client, sid) == "idle"
        idle = client.get(f"/api/session/{sid}", headers=HEADERS).json()
        assert idle["run"] is None
        rows = {row["session_id"]: row for row in client.get("/api/sessions", headers=HEADERS).json()}
        assert rows[sid]["running"] is False and rows[sid]["stoppable"] is False
    assert len(adapter.specs) == 1


def test_session_run_falls_back_to_run_json_when_unowned(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """A busy session without a registry entry (task loop) reads run.json."""
    del tmp_volume
    app, _adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert wait_idle(client, sid) == "idle"
        directory = manager.sessions_root / sid
        meta = json.loads((directory / "meta.json").read_text())
        meta["state"] = "agent_running"
        (directory / "meta.json").write_text(json.dumps(meta))
        (directory / "run.json").write_text(
            json.dumps({"agent": "hermes", "started_at": "2026-12-04T00:00:00Z", "owned": True})
        )
        detail = client.get(f"/api/session/{sid}", headers=HEADERS).json()
        assert detail["run"]["agent"] == "hermes"
        rows = {row["session_id"]: row for row in client.get("/api/sessions", headers=HEADERS).json()}
        assert rows[sid]["running"] is True and rows[sid]["stoppable"] is False


def test_session_run_synthetic_when_busy_without_entry_or_run_json(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """Final review 3: a busy session run by the task loop / scheduler (no
    registry entry, no run.json) reports a read-only synthetic run."""
    del tmp_volume
    app, _adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert wait_idle(client, sid) == "idle"
        directory = manager.sessions_root / sid
        meta = json.loads((directory / "meta.json").read_text())
        meta["state"] = "agent_running"
        (directory / "meta.json").write_text(json.dumps(meta))
        (directory / "run.json").unlink(missing_ok=True)
        detail = client.get(f"/api/session/{sid}", headers=HEADERS).json()
        assert detail["run"] == {
            "agent": None,
            "pipeline": None,
            "surface": None,
            "started_at": None,
            "elapsed_s": None,
            "last_status": None,
            "queued": 0,
            "owned": False,
        }


# ----------------------------------------------------------------------
# fix-blocked-sessions Task 7: live run registry, /stop
# ----------------------------------------------------------------------
def _finals(cfg: HarnessConfig, sid: str) -> list[dict]:
    return [r["data"] for r in transcript_records(cfg, sid) if r.get("kind") == "agent_final"]


def _drain(queue) -> list[tuple[str, dict]]:
    items = []
    while not queue.empty():
        items.append(queue.get_nowait())
    return items


def _start_running(client: TestClient, text: str = "hello") -> str:
    sid = client.post("/api/chat", json={"text": text}, headers=HEADERS).json()["session_id"]
    assert _wait_for(lambda: _state(client, sid) == "agent_running")
    return sid


def test_run_registered_while_running(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, _adapter, _bus, manager = make_app(cfg, delay_s=0.5)
    with TestClient(app) as client:
        sid = _start_running(client)
        snapshot = manager.runs.snapshot(sid)
        assert snapshot is not None and snapshot["agent"] == "opencode"
        assert snapshot["surface"] == "web"
        assert (manager.sessions_root / sid / "run.json").is_file()
        assert wait_idle(client, sid) == "idle"
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None)
        assert not (manager.sessions_root / sid / "run.json").exists()


def test_stop_command_interrupts_run(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, bus, manager = make_app(cfg, delay_s=5)
    queue = bus.subscribe("test-stop")
    with TestClient(app) as client:
        sid = _start_running(client)
        started = time.monotonic()
        body = client.post("/api/chat", json={"text": "/stop", "session_id": sid}, headers=HEADERS)
        assert body.status_code == 200
        assert body.json()["ok"] is True and body.json()["command"] == "stop"
        assert wait_idle(client, sid, timeout_s=3) == "idle"
        assert time.monotonic() - started < 3
        assert manager.runs.snapshot(sid) is None
    finals = _finals(cfg, sid)
    assert len(finals) == 1
    assert finals[0]["text"] == "[stopped] stopped by user"
    assert finals[0]["meta"]["failed"] is True and finals[0]["meta"]["stopped"] is True
    published = [payload for topic, payload in _drain(queue) if topic == "reply.final"]
    assert len(published) == 1 and published[0]["text"] == "[stopped] stopped by user"
    assert published[0]["meta"]["stopped"] is True
    assert len(adapter.specs) == 1


def test_stop_while_settling_answers_already_finishing(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    import threading

    del tmp_volume
    app, _adapter, bus, _manager = make_app(cfg, delay_s=0.05)
    entered = threading.Event()
    original = bus.publish

    async def slow_publish(topic: str, payload: object) -> None:
        if topic == "reply.final":
            entered.set()
            await asyncio.sleep(1.0)
        await original(topic, payload)

    bus.publish = slow_publish  # type: ignore[method-assign]
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert entered.wait(5)
        body = client.post(
            "/api/chat", json={"text": "/stop", "session_id": sid}, headers=HEADERS
        ).json()
        assert "already finishing" in body["text"]
        assert wait_idle(client, sid) == "idle"
    finals = _finals(cfg, sid)
    assert [final["text"] for final in finals] == ["done"]


def test_stop_reaps_adapter_stream_before_reply(
    tmp_volume: Path, cfg: HarnessConfig, monkeypatch
) -> None:
    """R5: a stop landing while the run awaits relay_status closes the adapter
    stream (its finally = the subprocess kill) before /stop answers."""
    import threading

    from bob_harness.gateway import app as app_module

    del tmp_volume
    entered = threading.Event()
    real_relay = app_module.relay_status

    async def blocking_relay(bus_, session, text):
        await real_relay(bus_, session, text)
        entered.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(app_module, "relay_status", blocking_relay)
    closed: list[bool] = []

    class StatusAdapter:
        def __init__(self) -> None:
            self.specs: list[RunSpec] = []

        async def run(self, spec: RunSpec) -> AsyncIterator[StreamEvent]:
            self.specs.append(spec)
            try:
                yield StreamEvent(kind="system", text="[status] phase plan started")
                await asyncio.sleep(30)
                yield StreamEvent(kind="final", final_text="never")
            finally:
                closed.append(True)

    adapter = StatusAdapter()
    app, *_ = make_app(cfg, adapters={"opencode": adapter, "hermes": adapter})
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert entered.wait(5)
        body = client.post(
            "/api/chat", json={"text": "/stop", "session_id": sid}, headers=HEADERS
        ).json()
        assert body["ok"] is True
        assert closed == [True]  # reaped BEFORE the /stop reply
        assert wait_idle(client, sid, timeout_s=3) == "idle"
    assert [final["text"] for final in _finals(cfg, sid)] == ["[stopped] stopped by user"]


def test_stop_cancelling_unstarted_task_still_settles(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """A stop landing between the spawn and the task's first step (its body
    and finally never run) still leaves the session usable."""
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=0)
    original_attach = manager.runs.attach

    def attach_then_stop(session_id, task, **kwargs):
        info = original_attach(session_id, task, **kwargs)
        info.cancel_reason = "stopped by user"
        task.cancel()
        return info

    manager.runs.attach = attach_then_stop  # type: ignore[method-assign]
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert _wait_for(lambda: _state(client, sid) == "failed")
        assert manager.runs.snapshot(sid) is None
        manager.runs.attach = original_attach  # type: ignore[method-assign]
        again = client.post("/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS)
        assert again.status_code == 200
        assert wait_idle(client, sid) == "idle"
    assert [final["text"] for final in _finals(cfg, sid)] == [
        "[stopped] stopped by user",
        "done",
    ]
    assert len(adapter.specs) == 1


def test_stop_during_routing_spawns_nothing(
    tmp_volume: Path, cfg: HarnessConfig, monkeypatch
) -> None:
    """R3: a /stop on the routing placeholder: no adapter run, a stopped
    final, and the session accepts the next message."""
    import threading

    del tmp_volume
    routing = threading.Event()
    original_route = RouterBrain.route_async
    calls = {"n": 0}

    async def slow_route(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            routing.set()
            await asyncio.sleep(0.8)
        return await original_route(self, *args, **kwargs)

    monkeypatch.setattr(RouterBrain, "route_async", slow_route)
    app, adapter, _bus, manager = make_app(
        cfg, outputs=[{"agent": "opencode", "task_title": "t"}] * 2, delay_s=0
    )
    with TestClient(app) as client:
        first: dict = {}

        def post_first() -> None:
            first["response"] = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS)

        worker = threading.Thread(target=post_first)
        worker.start()
        assert routing.wait(5)
        rows = client.get("/api/sessions", headers=HEADERS).json()
        assert len(rows) == 1 and rows[0]["state"] == "routing"
        sid = rows[0]["session_id"]
        stop = client.post("/api/chat", json={"text": "/stop", "session_id": sid}, headers=HEADERS)
        assert stop.json()["ok"] is True
        worker.join(10)
        assert first["response"].status_code == 200
        assert first["response"].json()["stopped"] is True
        assert _state(client, sid) == "failed"
        assert manager.runs.snapshot(sid) is None
        assert adapter.specs == []
        again = client.post("/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS)
        assert again.status_code == 200
        assert wait_idle(client, sid) == "idle"
    assert [f["text"] for f in _finals(cfg, sid)] == ["[stopped] stopped by user", "done"]
    assert len(adapter.specs) == 1


# ----------------------------------------------------------------------
# fix-blocked-sessions Task 8: queue messages sent to a running session (D1)
# ----------------------------------------------------------------------
class GatedAdapter:
    """Test adapter: one chunk, then waits for the test to ``release()`` the
    current run (thread-safe), then a final. No timing assumptions."""

    def __init__(self) -> None:
        import threading

        self.specs: list[RunSpec] = []
        self._gates: list[threading.Event] = []
        self._lock = threading.Lock()

    def release(self, index: int = 0) -> None:
        import threading

        with self._lock:
            while len(self._gates) <= index:
                self._gates.append(threading.Event())
            self._gates[index].set()

    def release_all(self) -> None:
        for index in range(8):
            self.release(index)

    async def run(self, spec: RunSpec) -> AsyncIterator[StreamEvent]:
        import threading

        index = len(self.specs)
        self.specs.append(spec)
        with self._lock:
            while len(self._gates) <= index:
                self._gates.append(threading.Event())
            gate = self._gates[index]
        yield StreamEvent(kind="chunk", text="working")
        while not gate.is_set():
            await asyncio.sleep(0.01)
        yield StreamEvent(kind="final", final_text="done")


def _gated_app(cfg: HarnessConfig, **kwargs) -> tuple:
    adapter = GatedAdapter()
    app, _unused, bus, manager = make_app(
        cfg, adapters={"opencode": adapter, "hermes": adapter}, **kwargs
    )
    return app, adapter, bus, manager


_QUEUED_NOTE = "queued ({pos}) — runs when the current agent run finishes · /stop to interrupt"


def _users(cfg: HarnessConfig, sid: str) -> list[dict]:
    return [r["data"] for r in transcript_records(cfg, sid) if r.get("kind") == "user"]


def test_chat_busy_session_queues_message(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, bus, manager = _gated_app(cfg)
    queue = bus.subscribe("test-queue")
    with TestClient(app) as client:
        sid = _start_running(client, "first")
        busy = client.post(
            "/api/chat", json={"text": "too soon", "session_id": sid}, headers=HEADERS
        )
        assert busy.status_code == 200
        assert busy.json() == {"queued": True, "position": 1, "session_id": sid}
        assert len(adapter.specs) == 1
        adapter.release(0)
        assert _wait_for(lambda: len(adapter.specs) == 2, timeout_s=5)
        adapter.release(1)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
        assert wait_idle(client, sid) == "idle"
    assert _users(cfg, sid) == [{"text": "first"}, {"text": "too soon", "queued": True}]
    notes = [
        payload
        for topic, payload in _drain(queue)
        if topic == "reply.chunk" and payload.get("source") == "system"
    ]
    assert [note["text"] for note in notes] == [_QUEUED_NOTE.format(pos=1)]
    assert len(adapter.specs) == 2
    assert "too soon" in adapter.specs[1].prompt
    assert [f["text"] for f in _finals(cfg, sid)] == ["done", "done"]

def test_chat_queued_transcript_write_failure_is_honest(
    tmp_volume: Path, cfg: HarnessConfig, monkeypatch, caplog
) -> None:
    """Final review 2: the message is queued before the transcript line is
    written; a failing write keeps it queued and says so (no 500)."""
    from bob_harness.session import Session

    del tmp_volume
    app, adapter, _bus, manager = _gated_app(cfg)
    original = Session.append_event

    async def flaky(self, kind, data=None, *args, **kwargs):
        if kind == "user" and isinstance(data, dict) and data.get("queued"):
            raise OSError("disk full")
        return await original(self, kind, data, *args, **kwargs)

    monkeypatch.setattr(Session, "append_event", flaky)
    with TestClient(app) as client:
        sid = _start_running(client, "first")
        with caplog.at_level("WARNING"):
            busy = client.post(
                "/api/chat", json={"text": "too soon", "session_id": sid}, headers=HEADERS
            )
        assert busy.status_code == 200
        assert busy.json() == {
            "queued": True,
            "position": 1,
            "session_id": sid,
            "warning": "transcript write failed",
        }
        assert any("transcript" in r.getMessage() for r in caplog.records)
        adapter.release(0)
        assert _wait_for(lambda: len(adapter.specs) == 2, timeout_s=5)
        adapter.release(1)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
        assert wait_idle(client, sid) == "idle"
    assert "too soon" in adapter.specs[1].prompt


def test_chat_two_queued_messages_run_as_one_turn(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, manager = _gated_app(cfg)
    with TestClient(app) as client:
        sid = _start_running(client, "first")
        one = client.post("/api/chat", json={"text": "second", "session_id": sid}, headers=HEADERS)
        two = client.post("/api/chat", json={"text": "third", "session_id": sid}, headers=HEADERS)
        assert one.json()["position"] == 1 and two.json()["position"] == 2
        adapter.release(0)
        assert _wait_for(lambda: len(adapter.specs) == 2, timeout_s=5)
        adapter.release(1)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
        assert wait_idle(client, sid) == "idle"
    assert len(adapter.specs) == 2
    assert "second\n\nthird" in adapter.specs[1].prompt

def test_stop_drops_queue_no_followup_run(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=5)
    with TestClient(app) as client:
        sid = _start_running(client, "first")
        queued = client.post("/api/chat", json={"text": "later", "session_id": sid}, headers=HEADERS)
        assert queued.json()["queued"] is True
        stop = client.post("/api/chat", json={"text": "/stop", "session_id": sid}, headers=HEADERS)
        assert stop.json()["ok"] is True
        assert 'dropped 1 queued message: "later"' in stop.json()["text"]
        assert wait_idle(client, sid, timeout_s=3) == "idle"
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None)
        time.sleep(0.3)
    assert len(adapter.specs) == 1


def test_busy_unowned_session_still_409(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """D6: a busy session without a registry entry (task loop) cannot queue."""
    del tmp_volume
    app, _adapter, _bus, _manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "first"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert wait_idle(client, sid) == "idle"
    meta_path = Path(cfg.storage.data_dir) / "sessions" / sid / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["state"] = "agent_running"
    meta_path.write_text(json.dumps(meta))
    app2, adapter2, *_ = make_app(cfg, delay_s=0)
    with TestClient(app2) as client:
        busy = client.post("/api/chat", json={"text": "hey", "session_id": sid}, headers=HEADERS)
        assert busy.status_code == 409
        assert busy.json()["detail"] == (
            "session busy: agent_running (run owned by the task loop/scheduler)"
        )
    assert _users(cfg, sid) == [{"text": "first"}]
    assert adapter2.specs == []


def test_message_in_idle_flush_window_is_queued_into_continuation(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """R2: a message landing after the move to idle but before the entry is
    dropped is queued (entry exists) and flushed — exactly 2 runs."""
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=0.05)
    original_move = manager.move
    slowed = {"n": 0}

    async def slow_move(session, state):
        await original_move(session, state)
        if state == "idle" and slowed["n"] == 0:
            slowed["n"] += 1
            await asyncio.sleep(0.8)

    manager.move = slow_move  # type: ignore[method-assign]
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "first"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert _wait_for(lambda: _state(client, sid) == "idle")
        assert manager.runs.active(sid)
        late = client.post("/api/chat", json={"text": "late", "session_id": sid}, headers=HEADERS)
        assert late.json()["queued"] is True
        assert _wait_for(lambda: len(adapter.specs) == 2, timeout_s=5)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
        time.sleep(0.3)
    assert len(adapter.specs) == 2
    assert "late" in adapter.specs[1].prompt


def test_shutting_down_never_flushes_queue(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """R4: with the app shutting down, a queued message starts no run."""
    del tmp_volume
    app, adapter, _bus, manager = _gated_app(cfg)
    with TestClient(app) as client:
        sid = _start_running(client, "first")
        queued = client.post("/api/chat", json={"text": "later", "session_id": sid}, headers=HEADERS)
        assert queued.json()["queued"] is True
        app.state.shutting_down = True
        adapter.release(0)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
        assert wait_idle(client, sid) == "idle"
        assert not app.state.agent_tasks  # no flush task scheduled
    assert len(adapter.specs) == 1

async def test_lifespan_exit_with_queue_starts_no_run(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """R4: the lifespan shutdown marks the app; a run ending afterwards (loop
    still alive) with a non-empty queue never spawns the follow-up run."""
    import httpx

    del tmp_volume
    app, adapter, _bus, manager = _gated_app(cfg)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        async with app.router.lifespan_context(app):
            assert app.state.shutting_down is False
            first = await client.post("/api/chat", json={"text": "first"}, headers=HEADERS)
            sid = first.json()["session_id"]
            queued = await client.post(
                "/api/chat", json={"text": "later", "session_id": sid}, headers=HEADERS
            )
            assert queued.json()["queued"] is True
        assert app.state.shutting_down is True
        adapter.release(0)
        for _ in range(500):
            if not app.state.agent_tasks:
                break
            await asyncio.sleep(0.01)
        assert not app.state.agent_tasks
    assert manager.runs.snapshot(sid) is None
    assert len(adapter.specs) == 1

def test_message_during_routing_is_queued(
    tmp_volume: Path, cfg: HarnessConfig, monkeypatch
) -> None:
    """R2/R3: routing has a placeholder entry, so a message then is queued
    (no parallel turn)."""
    import threading

    del tmp_volume
    routing = threading.Event()
    original_route = RouterBrain.route_async
    calls = {"n": 0}

    async def slow_route(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            routing.set()
            await asyncio.sleep(0.6)
        return await original_route(self, *args, **kwargs)

    monkeypatch.setattr(RouterBrain, "route_async", slow_route)
    app, adapter, _bus, manager = make_app(
        cfg, outputs=[{"agent": "opencode", "task_title": "t"}] * 2, delay_s=0.05
    )
    with TestClient(app) as client:
        first: dict = {}
        worker = threading.Thread(
            target=lambda: first.setdefault(
                "response", client.post("/api/chat", json={"text": "hello"}, headers=HEADERS)
            )
        )
        worker.start()
        assert routing.wait(5)
        sid = client.get("/api/sessions", headers=HEADERS).json()[0]["session_id"]
        queued = client.post("/api/chat", json={"text": "more", "session_id": sid}, headers=HEADERS)
        assert queued.json()["queued"] is True
        worker.join(10)
        assert _wait_for(lambda: len(adapter.specs) == 2, timeout_s=5)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
    assert "more" in adapter.specs[1].prompt


def test_chat_command_leaves_pinned_transcript_untouched(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert wait_idle(client, sid) == "idle"
        transcript = manager.sessions_root / sid / "transcript.jsonl"
        before = transcript.read_bytes()
        body = client.post(
            "/api/chat", json={"text": "/sessions", "session_id": sid}, headers=HEADERS
        ).json()
        assert body["ok"] is True and body["session_id"] == sid
        assert transcript.read_bytes() == before
    assert len(adapter.specs) == 1


# ----------------------------------------------------------------------
# UI improvement 3: reply.final response/info/activity split
# ----------------------------------------------------------------------
HERMES_FINAL = (
    "Yo!\nResume this session with:\n  hermes --resume 20261130_152549_924281 -p simple\n"
    "Session:        20261130_152549_924281\nMessages:       2 (1 user, 0 tool calls)"
)


def test_final_meta_carries_split(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, _adapter, bus, _manager = make_app(
        cfg,
        outputs=[{"agent": "hermes", "task_title": "hi"}],
        events=[
            StreamEvent(
                kind="final", final_text=HERMES_FINAL, session_ref="20261130_152549_924281"
            )
        ],
        delay_s=0,
    )
    queue = bus.subscribe("t")  # before the app loop starts; drained sync after idle
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hi"}, headers=HEADERS).json()["session_id"]
        assert wait_idle(client, sid) == "idle"
        events = client.get(f"/api/session/{sid}", headers=HEADERS).json()["events"]
        published: list[tuple[str, dict]] = []
        while not queue.empty():
            published.append(queue.get_nowait())
    final = next(e for e in events if e["kind"] == "agent_final")
    assert final["data"]["text"] == HERMES_FINAL  # unchanged for Discord/back-compat
    assert final["data"]["meta"]["response"] == "Yo!"
    assert final["data"]["meta"]["info"].startswith("Resume this session with:")
    assert final["data"]["meta"]["activity"] == []
    # The bus payload (relayed verbatim over SSE) carries the same split.
    payload = next(p for topic, p in published if topic == "reply.final")
    assert payload["text"] == HERMES_FINAL
    assert payload["meta"]["response"] == "Yo!"
    assert payload["meta"]["info"].startswith("Resume this session with:")
    assert payload["meta"]["activity"] == []
    # On disk too (new transcripts carry the split; no read-side work needed).
    disk_final = next(r for r in transcript_records(cfg, sid) if r["kind"] == "agent_final")
    assert disk_final["data"]["meta"]["response"] == "Yo!"


def test_failed_final_has_no_split(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, _adapter, _bus, _manager = make_app(
        cfg,
        outputs=[{"agent": "hermes", "task_title": "hi"}],
        events=[StreamEvent(kind="failed", error="boom")],
        delay_s=0,
    )
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hi"}, headers=HEADERS).json()["session_id"]
        assert wait_idle(client, sid) == "idle"  # a failed run returns to idle
        events = client.get(f"/api/session/{sid}", headers=HEADERS).json()["events"]
    final = next(e for e in events if e["kind"] == "agent_final")
    meta = final["data"]["meta"]
    assert meta["failed"] is True
    assert final["data"]["text"] == "[run failed] boom"
    for key in ("response", "info", "activity"):
        assert key not in meta
    disk_final = next(r for r in transcript_records(cfg, sid) if r["kind"] == "agent_final")
    assert "response" not in disk_final["data"]["meta"]


def test_transcript_enriches_legacy_final(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, _adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hi"}, headers=HEADERS).json()["session_id"]
        assert wait_idle(client, sid) == "idle"
        transcript = manager.sessions_root / sid / "transcript.jsonl"
        # A final recorded before improvement 3: text + meta, no split keys.
        JsonlWriter(transcript).append(
            {
                "ts": datetime.now(UTC).isoformat(),
                "session_id": sid,
                "kind": "agent_final",
                "state": "idle",
                "data": {"text": HERMES_FINAL, "meta": {"agent": "hermes"}},
            }
        )
        before = transcript.read_bytes()
        events = client.get(f"/api/session/{sid}", headers=HEADERS).json()["events"]
        after = transcript.read_bytes()
    legacy = [e for e in events if e["kind"] == "agent_final"][-1]
    assert legacy["data"]["text"] == HERMES_FINAL
    assert legacy["data"]["meta"]["agent"] == "hermes"
    assert legacy["data"]["meta"]["response"] == "Yo!"
    assert legacy["data"]["meta"]["info"].startswith("Resume this session with:")
    assert legacy["data"]["meta"]["activity"] == []
    assert after == before  # enrichment is read-side only
    raw = [r for r in read_jsonl(transcript) if r["kind"] == "agent_final"][-1]
    assert raw["data"]["meta"] == {"agent": "hermes"}


# ----------------------------------------------------------------------
# Task 26: /clear over the web API (the new_session intent unpins)
# ----------------------------------------------------------------------
def _idle_session(client: TestClient, text: str = "hello") -> str:
    sid = client.post("/api/chat", json={"text": text}, headers=HEADERS).json()["session_id"]
    assert wait_idle(client, sid) == "idle"
    return sid


def test_chat_clear_current_unpins_and_deletes(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = _idle_session(client)
        runs = len(adapter.specs)
        ledger = _ledger_rows(cfg)
        response = client.post(
            "/api/chat", json={"text": "/clear", "session_id": sid}, headers=HEADERS
        )
        assert response.status_code == 200
        body = response.json()
        assert body["command"] == "clear" and body["ok"] is True
        assert body["session_id"] is None and body["new_session"] is True
        assert body["data"] == {"cleared": [sid], "status": None}
        assert body["text"].startswith(f"cleared session {sid} — ")
        assert "new conversation" in body["text"]
        assert not (manager.sessions_root / sid).exists()
        # the stale registry entry is evicted: the old id is gone for good
        again = client.post(
            "/api/chat", json={"text": "hi", "session_id": sid}, headers=HEADERS
        )
        assert again.status_code == 404
        assert again.json()["detail"] == "unknown session id"
        assert not (manager.sessions_root / sid).exists()
    assert len(adapter.specs) == runs  # neither the command nor the 404 ran anything
    assert _ledger_rows(cfg) == ledger


def test_chat_clear_unpins(tmp_volume: Path, cfg: HarnessConfig) -> None:
    del tmp_volume
    app, _adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = _idle_session(client)
        body = client.post(
            "/api/chat", data={"text": "/clear", "session_id": sid}, headers=HEADERS
        ).json()
        assert body["command"] == "clear" and body["ok"] is True
        assert body["new_session"] is True
        assert body["session_id"] is None
        assert f"cleared session {sid}" in body["text"]
    assert not (manager.sessions_root / sid).exists()


def test_chat_clear_status_keeps_other_pinned_session(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    del tmp_volume
    app, adapter, _bus, manager = make_app(cfg, delay_s=0.3)
    with TestClient(app) as client:
        idle_sid = _idle_session(client, "first")
        busy_sid = client.post("/api/chat", json={"text": "second"}, headers=HEADERS).json()[
            "session_id"
        ]
        body = client.post(
            "/api/chat", json={"text": "/clear idle", "session_id": busy_sid}, headers=HEADERS
        ).json()
        assert body["ok"] is True and body["command"] == "clear"
        assert body["text"] == f"cleared 1 idle session: {idle_sid}"
        assert body["session_id"] == busy_sid and body["new_session"] is False
        assert body["data"] == {"cleared": [idle_sid], "status": "idle"}
        assert wait_idle(client, busy_sid) == "idle"
    assert not (manager.sessions_root / idle_sid).exists()
    assert (manager.sessions_root / busy_sid).is_dir()
    assert len(adapter.specs) == 2


def test_chat_clear_status_named_session_id_is_not_bulk(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """The web id guard accepts ``session_id="idle"``; an empty /clear never
    goes through the status lookup, so nothing is bulk-deleted."""
    del tmp_volume
    app, _adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = _idle_session(client)
        body = client.post(
            "/api/chat", json={"text": "/clear", "session_id": "idle"}, headers=HEADERS
        ).json()
        assert body["ok"] is False and body["command"] == "clear"
        assert body["text"] == "unknown session: idle"
        assert body["new_session"] is False
    assert (manager.sessions_root / sid).is_dir()


def test_chat_clear_current_already_deleted_elsewhere_unpins(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    del tmp_volume
    app, _adapter, _bus, manager = make_app(cfg, delay_s=0)
    with TestClient(app) as client:
        sid = _idle_session(client)
        SessionManager(cfg).delete(sid)  # e.g. the terminal CLI, another process
        body = client.post(
            "/api/chat", json={"text": "/clear", "session_id": sid}, headers=HEADERS
        ).json()
        assert body["ok"] is True and body["command"] == "clear"
        assert body["text"].startswith(f"session {sid} no longer exists — nothing to clear")
        assert body["new_session"] is True and body["session_id"] is None
        assert body["data"] == {"cleared": [], "status": None}
    assert not (manager.sessions_root / sid).exists()


# ----------------------------------------------------------------------
# fix-blocked-sessions chunk 3 review fixes
# ----------------------------------------------------------------------
def test_turn_failing_after_routing_ends_failed_not_stuck(
    tmp_volume: Path, cfg: HarnessConfig
) -> None:
    """Review 1: a 503 (no adapter wired) after routing leaves the session
    ``failed`` (never stuck in routing) and the entry dropped."""
    del tmp_volume
    adapter = GatedAdapter()
    app, _a, _bus, manager = make_app(
        cfg,
        outputs=[
            {"agent": "opencode", "task_title": "t"},
            {"agent": "hermes", "task_title": "t"},
        ],
        adapters={"hermes": adapter},
    )
    with TestClient(app) as client:
        first = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS)
        assert first.status_code == 503
        rows = client.get("/api/sessions", headers=HEADERS).json()
        assert len(rows) == 1
        sid = rows[0]["session_id"]
        assert rows[0]["state"] == "failed"
        assert not manager.runs.active(sid)
        adapter.release_all()
        again = client.post("/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS)
        assert again.status_code == 200 and "queued" not in again.json()
        assert wait_idle(client, sid) == "idle"
    assert len(adapter.specs) == 1


def test_route_crash_ends_failed_not_stuck(
    tmp_volume: Path, cfg: HarnessConfig, monkeypatch
) -> None:
    del tmp_volume
    original_route = RouterBrain.route_async
    calls = {"n": 0}

    async def crashing_route(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("router exploded")
        return await original_route(self, *args, **kwargs)

    monkeypatch.setattr(RouterBrain, "route_async", crashing_route)
    app, adapter, _bus, manager = _gated_app(cfg)
    adapter.release_all()
    with TestClient(app, raise_server_exceptions=False) as client:
        first = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS)
        assert first.status_code == 500
        sid = client.get("/api/sessions", headers=HEADERS).json()[0]["session_id"]
        assert _state(client, sid) == "failed"
        assert not manager.runs.active(sid)
        again = client.post("/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS)
        assert again.status_code == 200 and "queued" not in again.json()
        assert wait_idle(client, sid) == "idle"


def test_user_line_crash_drops_placeholder(
    tmp_volume: Path, cfg: HarnessConfig, monkeypatch
) -> None:
    """Review 2: any exception after register_pending drops the entry."""
    from bob_harness.session import Session

    del tmp_volume
    app, adapter, _bus, manager = _gated_app(cfg)
    adapter.release_all()
    with TestClient(app, raise_server_exceptions=False) as client:
        sid = client.post("/api/chat", json={"text": "first"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert wait_idle(client, sid) == "idle"
        original_append = Session.append_event

        async def failing_append(self, kind, data=None, *args, **kwargs):
            if kind == "user":
                raise RuntimeError("disk gremlin")
            return await original_append(self, kind, data, *args, **kwargs)

        monkeypatch.setattr(Session, "append_event", failing_append)
        response = client.post(
            "/api/chat", json={"text": "boom", "session_id": sid}, headers=HEADERS
        )
        assert response.status_code == 500
        assert not manager.runs.active(sid)


def test_unclean_end_drops_queue_honestly(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """Review 3: queued messages dropped because the run did not end idle are
    announced (bus chunk + transcript system note)."""
    from bob_harness.errors import SessionFSMError

    del tmp_volume
    app, adapter, bus, manager = _gated_app(cfg)
    queue = bus.subscribe("test-drop")
    original_move = manager.move

    async def broken_move(session, state):
        if state == "relaying":
            raise SessionFSMError(session.id, session.state, state)
        await original_move(session, state)

    manager.move = broken_move  # type: ignore[method-assign]
    note = "[harness] dropped 1 queued message(s) — the run did not end cleanly"
    with TestClient(app) as client:
        sid = _start_running(client, "first")
        queued = client.post("/api/chat", json={"text": "later", "session_id": sid}, headers=HEADERS)
        assert queued.json()["queued"] is True
        adapter.release(0)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
    assert len(adapter.specs) == 1
    notes = [
        r["data"].get("note")
        for r in transcript_records(cfg, sid)
        if r.get("kind") == "system"
    ]
    assert note in notes
    chunks = [
        payload["text"]
        for topic, payload in _drain(queue)
        if topic == "reply.chunk" and payload.get("source") == "system"
    ]
    assert note in chunks


def test_flush_failure_lands_on_transcript(tmp_volume: Path, cfg: HarnessConfig) -> None:
    """Review 4: a queued turn that cannot start writes a failed agent_final."""
    del tmp_volume
    adapter = GatedAdapter()
    app, _a, _bus, manager = make_app(
        cfg,
        outputs=[
            {"agent": "opencode", "task_title": "t"},
            {"agent": "hermes", "task_title": "t"},
        ],
        adapters={"opencode": adapter},
    )
    with TestClient(app) as client:
        sid = _start_running(client, "first")
        queued = client.post("/api/chat", json={"text": "later", "session_id": sid}, headers=HEADERS)
        assert queued.json()["queued"] is True
        adapter.release(0)
        assert _wait_for(lambda: manager.runs.snapshot(sid) is None, timeout_s=5)
        assert _wait_for(lambda: len(_finals(cfg, sid)) == 2, timeout_s=5)
        assert _state(client, sid) == "failed"
    finals = _finals(cfg, sid)
    assert finals[1]["text"].startswith("[run failed] queued messages not run: ")
    assert finals[1]["meta"]["failed"] is True
    assert len(adapter.specs) == 1


def test_handoff_registers_child_before_routing(
    tmp_volume: Path, cfg: HarnessConfig, monkeypatch
) -> None:
    """Review 6: the handoff child holds a placeholder while routing, and an
    early exit (503: no adapter wired) drops it."""
    del tmp_volume
    seen: list[bool] = []
    original_route = RouterBrain.route_async
    hermes = GatedAdapter()
    hermes.release_all()
    app, _a, _bus, manager = make_app(
        cfg,
        outputs=[
            {"agent": "hermes", "task_title": "parent"},
            {"agent": "opencode", "task_title": "child"},
        ],
        adapters={"hermes": hermes},
    )

    async def recording_route(self, text, *, session=None, **kwargs):
        if session is not None and session.parent_session:
            seen.append(manager.runs.active(session.id))
        return await original_route(self, text, session=session, **kwargs)

    monkeypatch.setattr(RouterBrain, "route_async", recording_route)
    with TestClient(app) as client:
        parent = client.post("/api/chat", json={"text": "start"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert wait_idle(client, parent) == "idle"
        block = "```HANDOFF\nAGENT: opencode\nPROMPT: finish the follow-up\n```"
        response = client.post(
            "/api/handoff", json={"session_id": parent, "text": block}, headers=HEADERS
        )
        assert response.status_code == 503
    assert seen == [True]
    children = [
        d.name for d in manager.sessions_root.iterdir() if d.is_dir() and d.name != parent
    ]
    assert len(children) == 1 and not manager.runs.active(children[0])
    # Final review 6: the early exit never leaves the child stuck mid-turn.
    child_meta = json.loads((manager.sessions_root / children[0] / "meta.json").read_text())
    assert child_meta["state"] == "failed"
