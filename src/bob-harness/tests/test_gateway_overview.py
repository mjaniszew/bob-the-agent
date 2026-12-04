"""Task 28: ``GET /api/overview`` (dashboard home summary) and the
psutil-free system readers in ``bob_harness.gateway.overview``."""

from __future__ import annotations

import asyncio
import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path

from fastapi.testclient import TestClient

import bob_harness
from bob_harness.gateway import overview
from bob_harness.scheduler import SchedulerEngine
from tests.test_gateway_app import HEADERS, make_app

_TOP_KEYS = {
    "version", "uptime_s", "status", "sessions", "tasks", "jobs", "skills", "agents",
    "router", "system", "user",
}


def _session(root: Path, sid: str, state: str, archived: bool = False) -> None:
    directory = root / "sessions" / sid
    directory.mkdir(parents=True)
    (directory / "meta.json").write_text(
        json.dumps({"session_id": sid, "state": state, "title": sid, "archived": archived}),
        encoding="utf-8",
    )


def _task(root: Path, tid: str, state: str) -> None:
    directory = root / "tasks" / tid
    directory.mkdir(parents=True)
    (directory / "state.json").write_text(json.dumps({"state": state}), encoding="utf-8")


def _skill(root: Path, slug: str) -> None:
    directory = root / "skills" / slug
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {slug.title()}\ndescription: does {slug}\n---\nbody\n", encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# version
# ---------------------------------------------------------------------------
def test_version_synced_with_pyproject() -> None:
    pyproject = Path(bob_harness.__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert bob_harness.__version__ == data["project"]["version"]


# ---------------------------------------------------------------------------
# system readers (fake /proc + cgroup under tmp_path)
# ---------------------------------------------------------------------------
def _fake_root(tmp_path: Path, *, mem_max: str | None = "1073741824",
               mem_current: str | None = "536870912") -> Path:
    root = tmp_path / "fsroot"
    cg = root / "sys" / "fs" / "cgroup"
    cg.mkdir(parents=True)
    if mem_current is not None:
        (cg / "memory.current").write_text(mem_current + "\n")
    if mem_max is not None:
        (cg / "memory.max").write_text(mem_max + "\n")
    proc = root / "proc"
    (proc / "self").mkdir(parents=True)
    (proc / "meminfo").write_text(
        "MemTotal:        4096000 kB\nMemFree:          100000 kB\n"
        "MemAvailable:    1024000 kB\n"
    )
    (proc / "self" / "status").write_text("Name:\tpython\nVmRSS:\t   51200 kB\nThreads:\t4\n")
    return root


def test_memory_from_cgroup_limit(tmp_path: Path) -> None:
    root = _fake_root(tmp_path)
    assert overview.read_memory(root) == {"used": 536870912, "limit": 1073741824}


def test_memory_unlimited_cgroup_falls_back_to_meminfo_total(tmp_path: Path) -> None:
    root = _fake_root(tmp_path, mem_max="max")
    assert overview.read_memory(root) == {"used": 536870912, "limit": 4096000 * 1024}


def test_memory_without_cgroup_uses_meminfo(tmp_path: Path) -> None:
    root = _fake_root(tmp_path, mem_max=None, mem_current=None)
    assert overview.read_memory(root) == {
        "used": (4096000 - 1024000) * 1024,
        "limit": 4096000 * 1024,
    }


def test_memory_unreadable_is_none(tmp_path: Path) -> None:
    assert overview.read_memory(tmp_path / "nothing-here") is None


def test_memory_garbage_is_none(tmp_path: Path) -> None:
    root = _fake_root(tmp_path, mem_max="garbage", mem_current="also garbage")
    (root / "proc" / "meminfo").write_text("nonsense\n")
    assert overview.read_memory(root) is None


def test_process_rss(tmp_path: Path) -> None:
    assert overview.read_process_rss(_fake_root(tmp_path)) == 51200 * 1024
    assert overview.read_process_rss(tmp_path / "missing") is None


def test_load_and_disk_readers(tmp_path: Path) -> None:
    load = overview.read_load(lambda: (0.123, 0.456, 0.789))
    assert load == [0.12, 0.46, 0.79]

    def _boom() -> tuple[float, float, float]:
        raise OSError("no loadavg")

    assert overview.read_load(_boom) is None
    disk = overview.read_disk(tmp_path)
    assert set(disk) == {"used", "total"}  # never the data dir path
    assert disk["total"] >= disk["used"] > 0
    assert overview.read_disk(tmp_path / "no" / "such" / "dir") is None


def test_build_system_shape(tmp_path: Path) -> None:
    system = overview.build_system(tmp_path, root=_fake_root(tmp_path))
    assert set(system) == {"load", "cpus", "memory", "process_rss", "disk"}
    empty = overview.build_system(tmp_path / "missing", root=tmp_path / "missing-root")
    assert empty["memory"] is None and empty["process_rss"] is None and empty["disk"] is None


# ---------------------------------------------------------------------------
# endpoint
# ---------------------------------------------------------------------------
def test_overview_requires_auth(cfg) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        assert client.get("/api/overview").status_code == 401


def test_overview_user_is_the_ui_username(tmp_volume: Path, cfg) -> None:
    """Task 28 sidebar user row: the configured web UI username (single-user
    login; never the password)."""
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        body = client.get("/api/overview", headers=HEADERS).json()
    assert body["user"] == cfg.ui.username
    assert "test-pass" not in json.dumps(body)


def test_overview_shape_and_counts(tmp_volume: Path, cfg) -> None:
    _session(tmp_volume, "AAAAAAAA", "idle")
    _session(tmp_volume, "BBBBBBBB", "idle")
    _session(tmp_volume, "CCCCCCCC", "agent_running")
    _session(tmp_volume, "DDDDDDDD", "agent_failed")
    _task(tmp_volume, "EEEEEEEE", "DONE")
    _task(tmp_volume, "FFFFFFFF", "DONE")
    _task(tmp_volume, "GGGGGGGG", "WAITING_INPUT")
    for slug in ("alpha", "beta"):
        _skill(tmp_volume, slug)
    ledger = tmp_volume / "state" / "router_ledger.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    ledger.write_text(
        json.dumps({"ts": f"{today}T01:00:00+00:00", "fallback": False}) + "\n"
        + json.dumps({"ts": f"{today}T02:00:00+00:00", "fallback": True}) + "\n"
        + json.dumps({"ts": "2001-01-01T00:00:00+00:00", "fallback": True}) + "\n",
        encoding="utf-8",
    )
    engine = SchedulerEngine(cfg, bus=None)
    for job_id, kind, extra in (
        ("j1", "drop_task", {"description": "x"}),
        ("j2", "spawn_agent", {"prompt": "y"}),
        ("j3", "spawn_agent", {}),
    ):
        asyncio.run(engine.add_job(
            {"id": job_id, "kind": kind, "schedule": {"type": "interval", "seconds": 60}, **extra},
            persist=False,
        ))
    app, *_ = make_app(cfg, scheduler_=engine)
    with TestClient(app) as client:
        resp = client.get("/api/overview", headers=HEADERS)
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == _TOP_KEYS
    assert body["version"] == bob_harness.__version__
    assert body["status"] == "running"
    assert isinstance(body["uptime_s"], (int, float)) and body["uptime_s"] >= 0
    assert body["sessions"] == {
        "total": 4,
        "by_state": {"agent_failed": 1, "agent_running": 1, "idle": 2},
        "active": 1,  # busy, not failed (commands/status.py rules)
    }
    assert body["tasks"] == {"total": 3, "by_state": {"DONE": 2, "WAITING_INPUT": 1}}
    assert body["jobs"] == {"total": 3, "by_kind": {"drop_task": 1, "spawn_agent": 2}}
    assert body["skills"] == {"count": 2, "names": ["Alpha", "Beta"]}
    assert body["router"] == {"calls_today": 2, "fallback_today": 1, "model": cfg.router.model}
    assert set(body["system"]) == {"load", "cpus", "memory", "process_rss", "disk"}


def test_overview_agents_never_leak_paths_or_secrets(tmp_volume: Path, cfg) -> None:
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        body = client.get("/api/overview", headers=HEADERS).json()
    agents = {agent["name"]: agent for agent in body["agents"]}
    assert set(agents) == {"hermes", "opencode"}
    hermes = agents["hermes"]
    assert hermes["enabled"] is cfg.agents.hermes.enabled
    assert hermes["default_profile"] == cfg.agents.hermes.default_profile
    assert hermes["profiles"] == sorted(cfg.agents.hermes.profile_timeouts)
    assert agents["opencode"]["default_agent"] == cfg.agents.opencode.default_agent
    for agent in agents.values():
        assert "bin" not in agent and "workdir_root" not in agent
    text = json.dumps(body)
    assert cfg.agents.hermes.bin not in text
    assert cfg.agents.opencode.workdir_root not in text
    assert cfg.router.base_url not in text
    assert cfg.api_key not in text


def test_overview_empty_and_unwired(tmp_volume: Path, cfg) -> None:
    app, *_ = make_app(cfg)  # no scheduler wired, empty data dir
    with TestClient(app) as client:
        body = client.get("/api/overview", headers=HEADERS).json()
    assert set(body) == _TOP_KEYS
    assert body["sessions"] == {"total": 0, "by_state": {}, "active": 0}
    assert body["tasks"] == {"total": 0, "by_state": {}}
    assert body["jobs"] is None  # scheduler not wired: honest null
    assert body["skills"] == {"count": 0, "names": []}
    assert body["router"]["calls_today"] == 0 and body["router"]["fallback_today"] == 0


def test_overview_skill_names_capped_at_12(tmp_volume: Path, cfg) -> None:
    for i in range(15):
        _skill(tmp_volume, f"s{i:02d}")
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        skills = client.get("/api/overview", headers=HEADERS).json()["skills"]
    assert skills["count"] == 15 and len(skills["names"]) == 12


def test_overview_unreadable_system_never_500(tmp_volume: Path, cfg, monkeypatch) -> None:
    def _boom(*_a, **_k):
        raise OSError("unreadable")

    monkeypatch.setattr(overview.os, "getloadavg", _boom)
    monkeypatch.setattr(overview.shutil, "disk_usage", _boom)
    monkeypatch.setattr(overview, "_SYSTEM_ROOT", tmp_volume / "no-such-root")
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        resp = client.get("/api/overview", headers=HEADERS)
    assert resp.status_code == 200
    system = resp.json()["system"]
    assert system["load"] is None and system["disk"] is None
    assert system["memory"] is None and system["process_rss"] is None


def test_overview_never_exposes_the_data_dir(tmp_volume: Path, cfg) -> None:
    """Final review: ``system.disk`` is ``{used, total}`` only — the data dir
    path never reaches the browser."""
    tmp_volume.mkdir(parents=True, exist_ok=True)
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        body = client.get("/api/overview", headers=HEADERS).json()
    disk = body["system"]["disk"]
    assert disk is not None and set(disk) == {"used", "total"}
    assert "path" not in disk
    assert str(cfg.storage.data_dir) not in json.dumps(body)


def test_overview_builds_off_the_event_loop(tmp_volume: Path, cfg, monkeypatch) -> None:
    """Final review: the file-reading ``build_overview`` runs in a worker
    thread, never blocking the gateway's event loop."""
    from bob_harness.gateway import app as app_module

    seen: list[bool] = []
    real = app_module.build_overview

    def _spy(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            seen.append(True)
        except RuntimeError:
            seen.append(False)
        return real(*args, **kwargs)

    monkeypatch.setattr(app_module, "build_overview", _spy)
    app, *_ = make_app(cfg)
    with TestClient(app) as client:
        assert client.get("/api/overview", headers=HEADERS).status_code == 200
    assert seen == [False]
