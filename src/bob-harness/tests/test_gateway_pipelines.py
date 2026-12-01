"""Gateway integration tests for long-running pipelines (task test-long-running-tasks)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bob_harness.config import HarnessConfig
from bob_harness.persist import AtomicCounter
from tests.test_e2e_scenarios import HEADERS, make_app, wait_idle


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
    from bob_harness.gateway import app as app_module
    from bob_harness.gateway import discord_bot
    from bob_harness.session import ACCEPTS_USER_MESSAGE

    assert ACCEPTS_USER_MESSAGE == frozenset(
        {"created", "idle", "failed", "agent_failed", "routing"}
    )
    assert discord_bot._ALLOWED_STATES is ACCEPTS_USER_MESSAGE
    assert "agent_failed" in app_module._SWITCHABLE_STATES
    assert "agent_failed" in discord_bot._SWITCHABLE_STATES
