"""Gateway integration tests for long-running pipelines (task test-long-running-tasks)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bob_harness.adapters.base import StreamEvent
from bob_harness.config import HarnessConfig
from bob_harness.persist import AtomicCounter, read_jsonl
from bob_harness.pipelines import load_pipeline_state
from tests.test_e2e_scenarios import HEADERS, make_app, wait_idle
from tests.test_pipelines_runner import PLAN, PhaseAdapter, _touch
from tests.test_router_pipelines import SCENARIO1, SCENARIO2, SCENARIO3


def test_chat_on_agent_failed_session_is_accepted(cfg: HarnessConfig) -> None:
    """D6: a session replay marked agent_failed (restart mid-run) takes a new message."""
    app, _adapter, _bus, _manager = make_app(cfg)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hi"}, headers=HEADERS).json()["session_id"]
        assert wait_idle(client, sid) == "idle"
    AtomicCounter(Path(cfg.storage.data_dir, "sessions", sid, "meta.json")).set(
        {"state": "agent_failed"}
    )
    app2, *_ = make_app(cfg)  # fresh manager = post-restart
    with TestClient(app2) as client:
        r = client.post("/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS)
        assert r.status_code == 200
        assert wait_idle(client, sid) == "idle"


def test_session_command_switches_to_agent_failed_session(cfg: HarnessConfig) -> None:
    """Scenario 3 resumes the scenario-1 session after redeploys: /session must
    accept a restart-interrupted (agent_failed) target."""
    app, _adapter, _bus, _manager = make_app(cfg)
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hi"}, headers=HEADERS).json()["session_id"]
        assert wait_idle(client, sid) == "idle"
    AtomicCounter(Path(cfg.storage.data_dir, "sessions", sid, "meta.json")).set(
        {"state": "agent_failed"}
    )
    app2, *_ = make_app(cfg)
    with TestClient(app2) as client:
        body = client.post("/api/chat", json={"text": f"/session {sid}"}, headers=HEADERS).json()
        assert body["ok"] is True and body["session_id"] == sid


def test_accepts_user_message_is_the_shared_gate() -> None:
    from bob_harness.gateway import discord_bot
    from bob_harness.session import ACCEPTS_USER_MESSAGE

    assert ACCEPTS_USER_MESSAGE == frozenset(
        {"created", "idle", "failed", "agent_failed", "routing"}
    )
    assert discord_bot._ALLOWED_STATES is ACCEPTS_USER_MESSAGE
    assert not hasattr(discord_bot, "_SWITCHABLE_STATES")  # switching is never refused


# ----------------------------------------------------------------------
# Task 10: pipeline dispatch + follow-up, [status] relay, per-profile refs
# ----------------------------------------------------------------------
_DOWN = ["not json at all", "still not json"]


def _pipeline_app(cfg: HarnessConfig, tmp_path: Path, outputs: list) -> tuple:
    cfg.agents.opencode.workdir_root = str(tmp_path / "projects")
    cfg.pipelines.results_root = str(tmp_path / "results")
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    app, _a, _bus, manager = make_app(cfg, outputs=outputs, adapters={"opencode": ad, "hermes": ad})
    return app, ad, manager


def _status_notes(data: dict) -> list[str]:
    return [
        e["data"]["note"]
        for e in data["events"]
        if e["kind"] == "system" and e["data"].get("source") == "status"
    ]


def _run_scenario1(client: TestClient) -> str:
    body = client.post("/api/chat", json={"text": SCENARIO1}, headers=HEADERS).json()
    assert body["route"]["pipeline"] == "coding" and body["route"]["agent"] == "opencode"
    sid = body["session_id"]
    assert wait_idle(client, sid, timeout_s=15) == "idle"
    return sid


def test_coding_pipeline_end_to_end_and_follow_up(cfg: HarnessConfig, tmp_path: Path) -> None:
    app, ad, _m = _pipeline_app(cfg, tmp_path, [{"agent": "opencode", "task_title": "news app"}])
    with TestClient(app) as client:
        sid = _run_scenario1(client)
        data = client.get(f"/api/session/{sid}?tail=500", headers=HEADERS).json()
        notes = _status_notes(data)
        assert notes and notes[0].startswith("[status] pipeline coding run 1 started")
        assert data["pipeline"]["kind"] == "coding"
        assert data["pipeline"]["runs"][0]["status"] == "done"
        assert [s.agent for s in ad.specs][:3] == ["plan", "code-reviewer", "build"]
        assert ad.specs[0].workdir.endswith(f"bob-harness-sessions/{sid}")
        assert ad.specs[0].prompt.count(SCENARIO1) == 1
        router = [e for e in data["events"] if e["kind"] == "router"]
        assert router[-1]["data"].get("pipeline") == "coding"
        finals = [e for e in data["events"] if e["kind"] == "agent_final"]
        assert len(finals) == 1 and "docs/PLAN.md" in finals[0]["data"]["text"]
        ad.specs.clear()
        client.post("/api/chat", json={"text": SCENARIO3, "session_id": sid}, headers=HEADERS)
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        assert ad.specs[0].agent == "plan" and ad.specs[0].resume_ref == "ses_1"
        assert ad.specs[0].workdir.endswith(f"bob-harness-sessions/{sid}")
        state = client.get(f"/api/session/{sid}", headers=HEADERS).json()["pipeline"]
        assert len(state["runs"]) == 2 and state["runs"][1]["follow_up"] is True
        assert state["runs"][1]["status"] == "done"
    meta = json.loads(Path(cfg.storage.data_dir, "sessions", sid, "meta.json").read_text())
    assert meta["agents_refs"] == {"opencode": "ses_1"}


@pytest.mark.parametrize(
    "second",
    [
        [{"agent": "hermes", "task_title": "dark mode", "profile": "simple"}],  # LLM says hermes
        _DOWN,  # provider down -> keyword fallback
    ],
)
def test_scenario3_follow_up_stays_on_coding_pipeline(
    cfg: HarnessConfig, tmp_path: Path, second: list
) -> None:
    outputs = [{"agent": "opencode", "task_title": "news app"}, *second]
    app, ad, _m = _pipeline_app(cfg, tmp_path, outputs)
    with TestClient(app) as client:
        sid = _run_scenario1(client)
        ad.specs.clear()
        body = client.post(
            "/api/chat", json={"text": SCENARIO3, "session_id": sid}, headers=HEADERS
        ).json()
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        assert body["route"]["agent"] == "opencode"
        assert [s.agent for s in ad.specs][:2] == ["plan", "build"]  # review_plan skipped
        assert ad.specs[0].resume_ref == "ses_1"
        runs = client.get(f"/api/session/{sid}", headers=HEADERS).json()["pipeline"]["runs"]
        assert [r["follow_up"] for r in runs] == [False, True]


def test_chat_turn_in_coding_session_stays_single_hermes_run(
    cfg: HarnessConfig, tmp_path: Path
) -> None:
    outputs = [
        {"agent": "opencode", "task_title": "news app"},
        {"agent": "hermes", "task_title": "status", "profile": "simple"},
    ]
    app, ad, _m = _pipeline_app(cfg, tmp_path, outputs)
    ad.replies["simple"] = ["it is done"]
    with TestClient(app) as client:
        sid = _run_scenario1(client)
        ad.specs.clear()
        client.post(
            "/api/chat", json={"text": "what is the status?", "session_id": sid}, headers=HEADERS
        )
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        assert [(s.agent, s.profile) for s in ad.specs] == [(None, "simple")]
        runs = client.get(f"/api/session/{sid}", headers=HEADERS).json()["pipeline"]["runs"]
        assert len(runs) == 1


def test_research_pipeline_dispatch(cfg: HarnessConfig, tmp_path: Path) -> None:
    cfg.pipelines.results_root = str(tmp_path / "results")

    def write(spec):
        if spec.profile == "researcher":
            name = "report.md"
        elif "materials-news.md" in spec.prompt:
            name = "materials-news.md"
        else:
            name = "materials-markets.md"
        target = Path(re.search(r"(\S+)/" + re.escape(name), spec.prompt).group(1))
        target.mkdir(parents=True, exist_ok=True)
        (target / name).write_text("# x\n" + "y" * 2000)

    ad = PhaseAdapter({"simple": "saved", "researcher": "saved report"}, on_run=write)
    app, *_ = make_app(
        cfg,
        outputs=[{"agent": "hermes", "task_title": "news"}],
        adapters={"opencode": ad, "hermes": ad},
    )
    with TestClient(app) as client:
        body = client.post("/api/chat", json={"text": SCENARIO2}, headers=HEADERS).json()
        sid = body["session_id"]
        assert body["route"]["pipeline"] == "research"
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        data = client.get(f"/api/session/{sid}?tail=500", headers=HEADERS).json()
    assert [s.profile for s in ad.specs] == ["simple", "simple", "researcher"]
    assert data["pipeline"]["kind"] == "research"
    assert data["pipeline"]["runs"][0]["status"] == "done"
    assert data["pipeline"]["results_dir"].endswith(f"/{sid}")
    assert _status_notes(data)[0].startswith("[status] pipeline research run 1 started")
    meta = json.loads(Path(cfg.storage.data_dir, "sessions", sid, "meta.json").read_text())
    assert meta["agents_refs"] == {"hermes:simple": "ses_1", "hermes:researcher": "ses_1"}


def test_status_lines_are_not_agent_chunks(cfg: HarnessConfig, tmp_path: Path) -> None:
    app, _ad, _m = _pipeline_app(cfg, tmp_path, [{"agent": "opencode", "task_title": "x"}])
    with TestClient(app) as client:
        sid = _run_scenario1(client)
        data = client.get(f"/api/session/{sid}?tail=500", headers=HEADERS).json()
    assert any("phase plan started" in n for n in _status_notes(data))
    chunks = [e["data"]["text"] for e in data["events"] if e["kind"] == "agent_chunk"]
    assert chunks and not any("[status]" in t for t in chunks)


def test_pipelines_disabled_falls_back_to_single_run(cfg: HarnessConfig, tmp_path: Path) -> None:
    cfg.pipelines.enabled = False
    app, ad, _m = _pipeline_app(cfg, tmp_path, [{"agent": "opencode", "task_title": "x"}])
    ad.replies["build"] = ["done"]
    with TestClient(app) as client:
        body = client.post("/api/chat", json={"text": SCENARIO1}, headers=HEADERS).json()
        assert wait_idle(client, body["session_id"], timeout_s=15) == "idle"
        assert (
            client.get(f"/api/session/{body['session_id']}", headers=HEADERS).json()["pipeline"]
            is None
        )
    assert len(ad.specs) == 1 and ad.specs[0].agent is None


def test_hermes_single_run_ref_keyed_by_profile(cfg: HarnessConfig) -> None:
    app, ad, *_ = make_app(
        cfg,
        outputs=[{"agent": "hermes", "task_title": "t", "profile": "researcher"}],
        events=[StreamEvent(kind="final", final_text="ok", session_ref="h_1")],
    )
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()["session_id"]
        wait_idle(client, sid)
        client.post("/api/chat", json={"text": "more", "session_id": sid}, headers=HEADERS)
        wait_idle(client, sid)
    meta = json.loads(Path(cfg.storage.data_dir, "sessions", sid, "meta.json").read_text())
    assert meta["agents_refs"] == {"hermes:researcher": "h_1"}
    assert [s.resume_ref for s in ad.specs] == [None, "h_1"]


def test_failed_run_still_records_known_ref(cfg: HarnessConfig) -> None:
    app, *_ = make_app(
        cfg,
        events=[
            StreamEvent(kind="started", session_ref="ses_9"),
            StreamEvent(kind="failed", error="boom"),
        ],
    )
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "code it"}, headers=HEADERS).json()[
            "session_id"
        ]
        wait_idle(client, sid)
    meta = json.loads(Path(cfg.storage.data_dir, "sessions", sid, "meta.json").read_text())
    assert meta["agents_refs"] == {"opencode": "ses_9"}


async def test_discord_turn_dispatches_pipeline(
    cfg: HarnessConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_discord_bot import _guild_turn, _make_bot

    cfg.agents.opencode.workdir_root = str(tmp_path / "projects")
    bot, _bus, _manager, _scripted, client = await _make_bot(cfg, monkeypatch, delay_s=0.0)
    ad = PhaseAdapter({"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, on_run=_touch)
    bot._adapters = {"opencode": ad, "hermes": ad}
    bot._adapter_cache.clear()
    try:
        session = await _guild_turn(bot, client, 5100, 5101, SCENARIO1)
        assert [s.agent for s in ad.specs] == ["plan", "code-reviewer", "build", "code-reviewer"]
        assert load_pipeline_state(session.session_dir)["runs"][0]["status"] == "done"
        notes = [
            r
            for r in read_jsonl(session.transcript_path)
            if r.get("kind") == "system" and (r.get("data") or {}).get("source") == "status"
        ]
        assert notes
        assert session.agents_refs == {"opencode": "ses_1"}
        shown = client.sent_to[5100] + [edit[1] for edit in client.edits]
        assert any("docs/PLAN.md" in m for m in shown), shown
    finally:
        await bot.stop()


# ----------------------------------------------------------------------
# Chunk-3 review fixes
# ----------------------------------------------------------------------
@pytest.mark.parametrize(
    ("second", "text"),
    [
        (
            {"agent": "hermes", "task_title": "s", "profile": "simple"},
            "make a summary of what was done",
        ),
        ({"agent": "opencode", "task_title": "s"}, "what is the status?"),
        ({"agent": "opencode", "task_title": "s"}, "make a summary of what was done"),
        ({"agent": "opencode", "task_title": "s"}, "thanks, looks good"),
    ],
)
def test_inquiry_in_coding_session_is_single_run(
    cfg: HarnessConfig, tmp_path: Path, second: dict, text: str
) -> None:
    app, ad, _m = _pipeline_app(cfg, tmp_path, [{"agent": "opencode", "task_title": "x"}, second])
    ad.replies["simple"] = ["summary"]
    ad.replies[None] = ["single opencode reply"]
    with TestClient(app) as client:
        sid = _run_scenario1(client)
        ad.specs.clear()
        body = client.post(
            "/api/chat", json={"text": text, "session_id": sid}, headers=HEADERS
        ).json()
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        assert body["route"]["pipeline"] is None
        assert len(ad.specs) == 1 and ad.specs[0].agent is None
        runs = client.get(f"/api/session/{sid}", headers=HEADERS).json()["pipeline"]["runs"]
        assert len(runs) == 1


def _mixed_adapter(tmp_path: Path) -> PhaseAdapter:
    def on_run(spec):
        _touch(spec)
        if spec.profile in ("simple", "researcher"):
            name = (
                "report.md"
                if spec.profile == "researcher"
                else (
                    "materials-news.md"
                    if "materials-news.md" in spec.prompt
                    else "materials-markets.md"
                )
            )
            target = Path(re.search(r"(\S+)/" + re.escape(name), spec.prompt).group(1))
            target.mkdir(parents=True, exist_ok=True)
            (target / name).write_text("# x\n" + "y" * 2000)

    return PhaseAdapter(
        {
            "plan": PLAN,
            "code-reviewer": "NO_ISSUES",
            "build": "done",
            "simple": "saved",
            "researcher": "saved report",
        },
        on_run=on_run,
    )


def test_research_turn_in_coding_session_keeps_coding_follow_up(
    cfg: HarnessConfig, tmp_path: Path
) -> None:
    cfg.agents.opencode.workdir_root = str(tmp_path / "projects")
    cfg.pipelines.results_root = str(tmp_path / "results")
    ad = _mixed_adapter(tmp_path)
    app, *_ = make_app(
        cfg,
        outputs=[{"agent": "opencode", "task_title": "x"}, {"agent": "hermes", "task_title": "y"}],
        adapters={"opencode": ad, "hermes": ad},
    )
    with TestClient(app) as client:
        sid = _run_scenario1(client)
        client.post("/api/chat", json={"text": SCENARIO2, "session_id": sid}, headers=HEADERS)
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        ad.specs.clear()
        body = client.post(
            "/api/chat", json={"text": SCENARIO3, "session_id": sid}, headers=HEADERS
        ).json()
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        state = client.get(f"/api/session/{sid}", headers=HEADERS).json()["pipeline"]
    assert body["route"]["agent"] == "opencode"
    assert ad.specs[0].agent == "plan" and ad.specs[0].resume_ref == "ses_1"
    # run 3's previous plan is run 1's (the research run 2 wrote no plan)
    assert "previous plan: docs/PLAN.md" in ad.specs[0].prompt
    assert state["kind"] == "coding"
    assert [(r["kind"], r["follow_up"]) for r in state["runs"]] == [
        ("coding", False),
        ("research", False),
        ("coding", True),
    ]


def test_legacy_hermes_ref_resumes_default_profile(cfg: HarnessConfig) -> None:
    app, _ad, _bus, _manager = make_app(
        cfg,
        outputs=[{"agent": "hermes", "task_title": "t"}],
        events=[StreamEvent(kind="final", final_text="ok", session_ref="h_new")],
    )
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "hello"}, headers=HEADERS).json()["session_id"]
        wait_idle(client, sid)
        meta_path = Path(cfg.storage.data_dir, "sessions", sid, "meta.json")
        meta = json.loads(meta_path.read_text())
        meta["agents_refs"] = {"hermes": "h_legacy"}
        meta_path.write_text(json.dumps(meta))
    app2, ad2, *_ = make_app(
        cfg,
        outputs=[{"agent": "hermes", "task_title": "t"}],
        events=[StreamEvent(kind="final", final_text="ok", session_ref="h_new")],
    )
    with TestClient(app2) as client:
        client.post("/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS)
        wait_idle(client, sid)
        client.post("/api/chat", json={"text": "more", "session_id": sid}, headers=HEADERS)
        wait_idle(client, sid)
    assert [s.resume_ref for s in ad2.specs] == ["h_legacy", "h_new"]
    refs = json.loads(Path(cfg.storage.data_dir, "sessions", sid, "meta.json").read_text())[
        "agents_refs"
    ]
    assert refs[f"hermes:{cfg.agents.hermes.default_profile}"] == "h_new"


def test_status_ticks_go_to_bus_but_not_transcript(cfg: HarnessConfig) -> None:
    tick = "[status] plan: running 1m00s, last activity: bash (3s ago)"
    milestone = "[status] phase plan finished in 5s"
    app, _ad, bus, _m = make_app(
        cfg,
        events=[
            StreamEvent(kind="system", text=tick),
            StreamEvent(kind="system", text=milestone),
            StreamEvent(kind="final", final_text="done"),
        ],
        delay_s=0.01,
    )
    queue = bus.subscribe("test-status")
    with TestClient(app) as client:
        sid = client.post("/api/chat", json={"text": "code it"}, headers=HEADERS).json()[
            "session_id"
        ]
        assert wait_idle(client, sid) == "idle"
        data = client.get(f"/api/session/{sid}?tail=500", headers=HEADERS).json()
    published = []
    while not queue.empty():
        topic, payload = queue.get_nowait()
        if topic == "reply.chunk" and payload.get("source") == "status":
            published.append(payload["text"])
    assert published == [tick, milestone]
    assert _status_notes(data) == [milestone]


@pytest.mark.parametrize("first_outcome", ["failed", "interrupted", "cancelled"])
def test_resend_after_coding_run_without_finished_plan_is_not_a_follow_up(
    cfg: HarnessConfig, tmp_path: Path, first_outcome: str
) -> None:
    """A first coding run that never finished its plan phase (failed at plan,
    restart-interrupted or cancelled before plan done) leaves no plan to
    follow up on: the resend runs as a fresh pipeline (review_plan runs)."""
    outputs = [
        {"agent": "opencode", "task_title": "news app"},
        {"agent": "opencode", "task_title": "news app"},
    ]
    app, ad, _m = _pipeline_app(cfg, tmp_path, outputs)
    ad.replies["plan"] = ["too short"]  # plan validator (>=200 chars) rejects it
    with TestClient(app) as client:
        body = client.post("/api/chat", json={"text": SCENARIO1}, headers=HEADERS).json()
        sid = body["session_id"]
        assert wait_idle(client, sid, timeout_s=15) in ("idle", "failed")
        state_path = Path(cfg.storage.data_dir, "sessions", sid, "pipeline.json")
        state = load_pipeline_state(state_path.parent)
        assert state["runs"][0]["status"] == "failed"
        if first_outcome != "failed":
            state["runs"][0]["status"] = first_outcome
            # cancelled between plan attempts / interrupted before plan recorded
            plan = [{"name": "plan", "status": "retrying"}] if first_outcome == "cancelled" else []
            state["runs"][0]["phases"] = plan
            AtomicCounter(state_path).set(state)
        ad.replies["plan"] = [PLAN]
        ad.specs.clear()
        client.post("/api/chat", json={"text": SCENARIO1, "session_id": sid}, headers=HEADERS)
        assert wait_idle(client, sid, timeout_s=15) == "idle"
        runs = client.get(f"/api/session/{sid}", headers=HEADERS).json()["pipeline"]["runs"]
    assert [s.agent for s in ad.specs][:2] == ["plan", "code-reviewer"]  # review_plan ran
    assert "previous plan" not in ad.specs[0].prompt
    assert [r["follow_up"] for r in runs] == [False, False]
    assert runs[1]["status"] == "done"


def test_pipeline_for_opencode_follow_up_needs_change_or_substantial_text(
    cfg: HarnessConfig, tmp_path: Path
) -> None:
    """In a coding-pipeline session a bare opencode route re-runs the coding
    pipeline only for a change request or a substantial (>=60 chars),
    non-inquiry text; short acknowledgements stay single runs."""
    from types import SimpleNamespace

    from bob_harness.gateway.pipeline_dispatch import pipeline_for
    from bob_harness.router import Route

    AtomicCounter(tmp_path / "pipeline.json").set(
        {"kind": "coding", "runs": [{"run": 1, "kind": "coding", "status": "done", "phases": []}]}
    )
    session = SimpleNamespace(session_dir=tmp_path)
    opencode = Route(agent="opencode", task_title="t", need_context=False, skill_hints=[])
    hermes = Route(
        agent="hermes", task_title="t", need_context=False, skill_hints=[], profile="simple"
    )
    assert pipeline_for(cfg, session, opencode, "thanks, looks good") is None
    assert pipeline_for(cfg, session, opencode, "ok") is None
    long_text = "please also wire the news feed to the backend pagination and keep the styling"
    assert len(long_text) >= 60
    assert pipeline_for(cfg, session, opencode, long_text) == "coding"
    assert pipeline_for(cfg, session, opencode, "add a dark mode button") == "coding"
    assert pipeline_for(cfg, session, hermes, long_text) is None


# ----------------------------------------------------------------------
# fix-blocked-sessions Task 7: registry status + /stop through a pipeline
# ----------------------------------------------------------------------
def test_pipeline_status_updates_registry(cfg: HarnessConfig) -> None:
    """A milestone [status] line lands in the registry snapshot and run.json.
    The adapter is gated after the status event (no timing race with the
    run finishing and removing run.json)."""
    import asyncio
    import threading
    import time

    milestone = "[status] phase plan finished in 5s"
    seen_status = threading.Event()
    release = threading.Event()

    class GatedStatusAdapter:
        def __init__(self) -> None:
            self.specs: list = []

        async def run(self, spec):
            self.specs.append(spec)
            yield StreamEvent(kind="system", text=milestone)
            seen_status.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            yield StreamEvent(kind="final", final_text="done")

    adapter = GatedStatusAdapter()
    app, _ad, _bus, manager = make_app(cfg, adapters={"opencode": adapter, "hermes": adapter})
    with TestClient(app) as client:
        try:
            sid = client.post("/api/chat", json={"text": "code it"}, headers=HEADERS).json()[
                "session_id"
            ]
            assert seen_status.wait(5)
            # the gateway notes the status after the adapter yielded it; the
            # run is held, so this converges (bounded) and cannot race the end
            deadline = time.monotonic() + 5
            snap = manager.runs.snapshot(sid)
            while (snap is None or snap["last_status"] != milestone) and time.monotonic() < deadline:
                time.sleep(0.01)
                snap = manager.runs.snapshot(sid)
            assert snap is not None and snap["last_status"] == milestone
            run_path = Path(cfg.storage.data_dir, "sessions", sid, "run.json")
            assert json.loads(run_path.read_text())["last_status"] == milestone
        finally:
            release.set()
        assert wait_idle(client, sid) == "idle"


def test_stop_cancels_real_pipeline_and_reaps_phase(cfg: HarnessConfig, tmp_path: Path) -> None:
    """R5: /stop through _run_agent over a real PipelineRunner (+ watchdog)
    marks the pipeline run cancelled and closes the phase stream."""
    import time

    cfg.agents.opencode.workdir_root = str(tmp_path / "projects")
    cfg.pipelines.results_root = str(tmp_path / "results")
    closed: list[str] = []

    class ReapedPhaseAdapter(PhaseAdapter):
        async def run(self, spec):
            try:
                async for event in super().run(spec):
                    yield event
            finally:
                closed.append(spec.agent or spec.profile)

    ad = ReapedPhaseAdapter(
        {"plan": PLAN, "code-reviewer": "NO_ISSUES", "build": "done"}, hang_first=True
    )
    app, _a, _bus, manager = make_app(
        cfg,
        outputs=[{"agent": "opencode", "task_title": "news app"}],
        adapters={"opencode": ad, "hermes": ad},
    )
    with TestClient(app) as client:
        body = client.post("/api/chat", json={"text": SCENARIO1}, headers=HEADERS).json()
        assert body["route"]["pipeline"] == "coding"
        sid = body["session_id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not ad.specs:
            time.sleep(0.02)
        assert ad.specs
        time.sleep(0.1)
        stop = client.post("/api/chat", json={"text": "/stop", "session_id": sid}, headers=HEADERS)
        assert stop.json()["ok"] is True
        assert closed == ["plan"]
        assert wait_idle(client, sid, timeout_s=5) == "idle"
        data = client.get(f"/api/session/{sid}?tail=500", headers=HEADERS).json()
    assert data["pipeline"]["runs"][-1]["status"] == "cancelled"
    finals = [e for e in data["events"] if e["kind"] == "agent_final"]
    assert [f["data"]["text"] for f in finals] == ["[stopped] stopped by user"]
    assert manager.runs.snapshot(sid) is None
