"""Task 28: ``SchedulerEngine.job_detail()`` + ``GET /api/schedule/{job_id}``
(the dashboard's job detail view; review revision R4)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bob_harness.persist import JsonlWriter
from bob_harness.scheduler import SchedulerEngine
from tests.test_gateway_app import HEADERS, make_app

_LONG_PROMPT = "summarise the inbox " + "p" * 400
_LONG_DESCRIPTION = "follow up " + "d" * 400
_SECRET_ARG = "--token=SUPERSECRET123"

SPAWN = {
    "id": "spawn-1",
    "kind": "spawn_agent",
    "schedule": {"type": "cron", "expr": "0 */5 * * * *"},
    "agent": "hermes",
    "prompt": _LONG_PROMPT,
    "channel": "chan-should-not-leak",
}
DROP = {
    "id": "drop-1",
    "kind": "drop_task",
    "schedule": {"type": "interval", "seconds": 90},
    "description": _LONG_DESCRIPTION,
}
SCRIPT = {
    "id": "script-1",
    "kind": "run_script",
    "schedule": {"type": "at", "iso": "2030-01-01T00:00:00+00:00"},
    "argv": ["/opt/data/scripts/backup.sh", _SECRET_ARG, "/very/private/path"],
    "timeout_s": 30,
}


def _ledger(cfg) -> Path:
    return Path(cfg.storage.data_dir) / "state" / "scheduler_runs_ledger.jsonl"


def _seed_ledger(cfg, rows: list[dict]) -> None:
    writer = JsonlWriter(_ledger(cfg))
    for row in rows:
        writer.append(row)


async def _engine(cfg, *specs: dict) -> SchedulerEngine:
    engine = SchedulerEngine(cfg, bus=None)
    for spec in specs:
        await engine.add_job(dict(spec), persist=False)
    return engine


async def test_cron_spawn_agent_detail_before_start(tmp_volume, cfg) -> None:
    engine = await _engine(cfg, SPAWN)
    detail = engine.job_detail("spawn-1")
    assert set(detail) == {"id", "kind", "created_ts", "schedule", "next_run", "payload", "runs"}
    assert detail["id"] == "spawn-1" and detail["kind"] == "spawn_agent"
    assert isinstance(detail["created_ts"], str)
    assert detail["schedule"] == {"type": "cron", "expr": "0 */5 * * * *"}
    assert detail["next_run"] is None  # pending job: no next_run_time before start
    assert detail["payload"] == {"agent": "hermes", "prompt": _LONG_PROMPT[:300]}
    assert detail["runs"] == []
    assert "chan-should-not-leak" not in json.dumps(detail)
    await engine.stop()


async def test_next_run_after_start_is_iso(tmp_volume, cfg) -> None:
    engine = await _engine(cfg, SPAWN)
    await engine.start()
    try:
        next_run = engine.job_detail("spawn-1")["next_run"]
        assert isinstance(next_run, str)
        assert datetime.fromisoformat(next_run).tzinfo is not None
    finally:
        await engine.stop()


async def test_interval_drop_task_detail(tmp_volume, cfg) -> None:
    engine = await _engine(cfg, DROP)
    detail = engine.job_detail("drop-1")
    assert detail["schedule"] == {"type": "interval", "seconds": 90}
    assert detail["payload"] == {"description": _LONG_DESCRIPTION[:300]}
    await engine.stop()


async def test_run_script_hides_argv(tmp_volume, cfg) -> None:
    engine = await _engine(cfg, SCRIPT)
    detail = engine.job_detail("script-1")
    assert detail["schedule"] == {"type": "at", "at": "2030-01-01T00:00:00+00:00"}
    assert detail["payload"] == {"script": "backup.sh", "args": 2, "timeout_s": 30}
    dumped = json.dumps(detail)
    for leak in (_SECRET_ARG, "SUPERSECRET123", "/very/private/path", "/opt/data/scripts"):
        assert leak not in dumped
    await engine.stop()


async def test_runs_last_ten_for_this_job_ts_outcome_only(tmp_volume, cfg) -> None:
    rows = []
    for i in range(14):
        rows.append({
            "ts": f"2026-12-03T10:{i:02d}:00+00:00",
            "job_id": "drop-1",
            "job_kind": "drop_task",
            "outcome": "fired" if i % 2 else "error",
            "detail": {"secret": "DETAIL-SHOULD-NOT-LEAK"},
            "channel": "CHANNEL-SHOULD-NOT-LEAK",
        })
        rows.append({"ts": f"2026-12-03T11:{i:02d}:00+00:00", "job_id": "other",
                     "job_kind": "drop_task", "outcome": "fired", "detail": {}})
    _seed_ledger(cfg, rows)
    engine = await _engine(cfg, DROP)
    runs = engine.job_detail("drop-1")["runs"]
    assert len(runs) == 10
    assert all(set(run) == {"ts", "outcome"} for run in runs)
    assert runs[0]["ts"] == "2026-12-03T10:04:00+00:00"
    assert runs[-1] == {"ts": "2026-12-03T10:13:00+00:00", "outcome": "fired"}
    dumped = json.dumps(runs)
    assert "SHOULD-NOT-LEAK" not in dumped
    await engine.stop()


async def test_unknown_job_raises_keyerror(tmp_volume, cfg) -> None:
    engine = await _engine(cfg)
    with pytest.raises(KeyError):
        engine.job_detail("nope")
    await engine.stop()


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------
def _wired_app(cfg, *specs: dict):
    engine = SchedulerEngine(cfg, bus=None)
    for spec in specs:
        asyncio.run(engine.add_job(dict(spec), persist=False))
    app, *_ = make_app(cfg, scheduler_=engine)
    return app, engine


def test_route_detail_seed_style_id(tmp_volume, cfg) -> None:
    daily = dict(SPAWN, id="daily-report")  # config-seeded ids are not base32
    app, _ = _wired_app(cfg, daily, SCRIPT)
    with TestClient(app) as client:
        resp = client.get("/api/schedule/daily-report", headers=HEADERS)
        assert resp.status_code == 200
        body = resp.json()
        assert body["id"] == "daily-report"
        assert body["schedule"] == {"type": "cron", "expr": "0 */5 * * * *"}
        script = client.get("/api/schedule/script-1", headers=HEADERS)
        assert script.status_code == 200
        assert "SUPERSECRET123" not in script.text


def test_route_detail_404_bad_and_unknown(tmp_volume, cfg) -> None:
    app, _ = _wired_app(cfg, SPAWN)
    with TestClient(app) as client:
        assert client.get("/api/schedule/unknown-job", headers=HEADERS).status_code == 404
        assert client.get("/api/schedule/bad%20id!", headers=HEADERS).status_code == 404
        assert client.get("/api/schedule/" + "a" * 65, headers=HEADERS).status_code == 404


def test_route_detail_503_and_401(tmp_volume, cfg) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/schedule/spawn-1", headers=HEADERS)
        assert resp.status_code == 503
        assert resp.json() == {"detail": "scheduler not wired"}
    app, _ = _wired_app(cfg, SPAWN)
    with TestClient(app) as client:
        assert client.get("/api/schedule/spawn-1").status_code == 401


def test_list_projection_unchanged(tmp_volume, cfg) -> None:
    """R11 regression: the LIST stays the safe projection (no expr/payload)."""
    app, engine = _wired_app(cfg, SPAWN, SCRIPT)
    with TestClient(app) as client:
        jobs = client.get("/api/schedule", headers=HEADERS).json()["jobs"]
    assert [set(job) for job in jobs] == [{"id", "kind", "created_ts", "schedule"}] * 2
    assert [job["schedule"] for job in jobs] == [{"type": "at"}, {"type": "cron"}]
    assert jobs == engine.list_jobs()
    assert "0 */5" not in json.dumps(jobs) and "backup.sh" not in json.dumps(jobs)
