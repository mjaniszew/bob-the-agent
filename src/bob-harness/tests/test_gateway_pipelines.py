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
    AtomicCounter(Path(cfg.storage.data_dir, "sessions", sid, "meta.json")).set({"state": "agent_failed"})
    app2, *_ = make_app(cfg)  # fresh manager = post-restart
    with TestClient(app2) as client:
        r = client.post("/api/chat", json={"text": "again", "session_id": sid}, headers=HEADERS)
        assert r.status_code == 200
        assert wait_idle(client, sid) == "idle"
