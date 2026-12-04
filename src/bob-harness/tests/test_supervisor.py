"""Tests for bob_harness.supervisor (--check report, data tree idempotence, /healthz)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import pathlib
import subprocess
import sys
import types
from typing import ClassVar

import pytest
from fastapi.testclient import TestClient

from bob_harness.config import HarnessConfig
from bob_harness.supervisor import ensure_data_tree, main

_DATA_DIR_NAMES = ("memory", "skills", "sessions", "tasks/inbox", "state", "logs")
_SEED_FILES = ("skills/INDEX.md", "logs/bob-harness.log", "state/budgets.json")
_CHECK_LINES = ("check: memory ok", "check: sessions ok", "check: skills ok", "check: tasks ok")


def _write_check_config(tmp_path: pathlib.Path) -> pathlib.Path:
    config_file = tmp_path / "config.yaml"
    config_file.write_text('api_key: "${BOB_HARNESS_API_KEY}"\n', encoding="utf-8")
    return config_file


def _snapshot_tree(
    data_dir: pathlib.Path,
) -> dict[str, tuple[bool, int, int]]:
    if not data_dir.is_dir():
        return {}
    snapshot: dict[str, tuple[bool, int, int]] = {}
    for base, _dir_names, file_names in os.walk(data_dir):
        for file_name in file_names:
            file_path = pathlib.Path(base, file_name)
            stat_result = file_path.stat()
            rel = file_path.relative_to(data_dir).as_posix()
            snapshot[rel] = (True, stat_result.st_size, stat_result.st_mtime_ns)
    return snapshot


def test_check_ok(
    tmp_volume: pathlib.Path,
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config_file = _write_check_config(tmp_path)
    exit_code = main(["--check", "--config", str(config_file)])
    assert exit_code == 0
    captured = capsys.readouterr()
    output = captured.out
    assert output.startswith("config ok\ncheck: . ok\n")
    for rel in _DATA_DIR_NAMES:
        assert f"check: {rel} ok" in output
    for rel in _SEED_FILES:
        assert f"check: {rel} ok" in output
    assert captured.err == ""


def test_check_missing_api_key(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("BOB_HARNESS_API_KEY", raising=False)
    config_file = _write_check_config(tmp_path)
    exit_code = main(["--check", "--config", str(config_file)])
    assert exit_code == 2
    captured = capsys.readouterr()
    assert "config error" in captured.err
    assert "BOB_HARNESS_API_KEY" in captured.err
    assert captured.out == ""


def test_tree_creation_idempotent(
    tmp_volume: pathlib.Path,
    cfg,
    supervisor_module,
) -> None:
    assert not tmp_volume.exists()
    ensure_data_tree(cfg)
    assert tmp_volume.is_dir()
    for rel in _DATA_DIR_NAMES:
        assert (tmp_volume / rel).is_dir()
    for rel in _SEED_FILES:
        assert (tmp_volume / rel).is_file()
    before = _snapshot_tree(tmp_volume)
    assert before
    supervisor_module.ensure_data_tree(cfg)
    assert _snapshot_tree(tmp_volume) == before


def test_budgets_file_is_single_json_line(tmp_volume: pathlib.Path, cfg) -> None:
    ensure_data_tree(cfg)
    budgets = tmp_volume / "state" / "budgets.json"
    content = budgets.read_text(encoding="utf-8")
    assert content == "{}\n"
    assert json.loads(content) == {}
    assert [leftover.name for leftover in budgets.parent.glob("*.tmp")] == []


def test_healthz_stub(supervisor_module) -> None:
    client = TestClient(supervisor_module.build_app())
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


@pytest.mark.smoke
def test_serve_smoke(
    tmp_volume: pathlib.Path,
    tmp_path: pathlib.Path,
) -> None:
    if os.environ.get("BOB_HARNESS_SMOKE_SUPERVISOR") != "1":
        pytest.skip("manual: uvicorn boot")
    exit_code = main(["--check", "--config", str(_write_check_config(tmp_path))])
    assert exit_code == 0


async def test_supervisor_start_bot_disabled_path(
    tmp_volume: pathlib.Path,
    cfg,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D18/R7 wiring: _start_bot is spawned exactly once when enabled+tokened,
    and short-circuits (never importing discord) when disabled at config or
    token level (cheap checks BEFORE the lazy import; spawn_bot re-checks)."""
    import bob_harness.gateway.discord_bot as discord_module
    from bob_harness.bus import Bus
    from bob_harness.session_manager import SessionManager
    from bob_harness.supervisor import _start_bot

    calls: list[object] = []

    async def _stub(cfg_arg, bus_arg, manager_arg, **_kwargs):
        calls.append(cfg_arg)

    monkeypatch.setattr(discord_module, "spawn_bot", _stub)
    bus = Bus()
    manager = SessionManager(cfg, bus=bus)
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "tok")

    assert await _start_bot(cfg, bus, manager) is None
    assert len(calls) == 1  # stub awaited once (enabled + tokened)

    disabled = cfg.model_copy(
        update={"discord": cfg.discord.model_copy(update={"enabled": False})}
    )
    assert await _start_bot(disabled, bus, manager) is None
    assert len(calls) == 1  # short-circuit: stub NOT called

    monkeypatch.delenv("DISCORD_BOT_TOKEN")
    reenabled = cfg.model_copy(
        update={"discord": cfg.discord.model_copy(update={"enabled": True})}
    )
    assert await _start_bot(reenabled, bus, manager) is None
    assert len(calls) == 1  # token-unset: stub still NOT called


# ---------------------------------------------------------------------------
# WP3 (R9): TaskLoop wiring in _serve
# ---------------------------------------------------------------------------


def _drive_serve(monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, str]]:
    """Patch the _serve seams (fake TaskLoop / SchedulerEngine / create_app /
    uvicorn / recording bus) and return the shared event log so tests can
    assert boot + shutdown order."""
    import uvicorn

    import bob_harness.gateway.app as gateway_app_module
    import bob_harness.taskloop as taskloop_module
    from bob_harness.bus import Bus

    events: list[tuple[object, str]] = []

    def record(actor: object, name: str) -> None:
        events.append((actor, name))

    class _FakeTaskLoop:
        instances: ClassVar[list[_FakeTaskLoop]] = []

        def __init__(self, cfg_arg, manager, bus=None, **_kwargs) -> None:
            self.cfg_arg = cfg_arg
            self.manager = manager
            self.bus = bus
            self.replay_calls = 0
            self.started = False
            self.stopped = False
            type(self).instances.append(self)

        def replay(self) -> dict[str, int]:
            self.replay_calls += 1
            record(self, "taskloop.replay")
            return {
                "tasks": 3,
                "requeued": 2,
                "failed_restarted": 1,
                "gate_restored": 4,
                "deps_waiting": 5,
            }

        def start(self) -> None:
            self.started = True
            record(self, "taskloop.start")

        async def stop(self) -> None:
            self.stopped = True
            record(self, "taskloop.stop")

    class _FakeScheduler:
        instances: ClassVar[list[_FakeScheduler]] = []

        def __init__(self, cfg_arg, manager=None, bus=None, **_kwargs) -> None:
            self.cfg_arg = cfg_arg
            self.manager = manager
            self.bus = bus
            self.restored = False
            self.started = False
            self.stopped = False
            type(self).instances.append(self)

        async def restore(self) -> dict[str, int]:
            self.restored = True
            record(self, "scheduler.restore")
            return {"restored": 1, "misfire_skipped": 0}

        async def start(self) -> None:
            self.started = True
            record(self, "scheduler.start")

        # WP4: the demand sink binds this bound method ref after a successful
        # start; the fake just needs to carry the attribute on the real path.
        async def submit_demand(self, demand: dict) -> dict:
            record(self, "scheduler.submit_demand")
            return {"id": "SD00000X", "kind": "drop_task", "created_ts": "ts"}

        async def stop(self) -> None:
            self.stopped = True
            record(self, "scheduler.stop")

    class _RecordingBus(Bus):
        async def aclose(self) -> None:
            record(self, "bus.aclose")
            await super().aclose()

    def _fake_create_app(cfg_arg, bus, manager, *, taskloop_=None):
        record(cfg_arg, "create_app")
        return object()

    class _FakeConfig:
        def __init__(self, app, **kwargs) -> None:
            self.app = app
            self.kwargs = kwargs

    class _FakeServer:
        def __init__(self, config) -> None:
            self.config = config

        async def serve(self) -> None:
            record(self, "serve")

    monkeypatch.setattr(taskloop_module, "TaskLoop", _FakeTaskLoop)
    # When bob_harness.scheduler is importable (WP1 landed) patch its attribute;
    # otherwise inject a safe fake module (monkeypatch auto-undoes setitem).
    try:
        import bob_harness.scheduler as scheduler_module
    except ModuleNotFoundError:
        scheduler_module = types.ModuleType("bob_harness.scheduler")
        scheduler_module.SchedulerEngine = _FakeScheduler  # type: ignore[attr-defined]
        scheduler_module.SchedulerError = Exception  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "bob_harness.scheduler", scheduler_module)
    else:
        monkeypatch.setattr(scheduler_module, "SchedulerEngine", _FakeScheduler)
    monkeypatch.setattr(gateway_app_module, "create_app", _fake_create_app)
    monkeypatch.setattr("bob_harness.supervisor.Bus", _RecordingBus)
    monkeypatch.setattr(uvicorn, "Config", _FakeConfig)
    monkeypatch.setattr(uvicorn, "Server", _FakeServer)
    return events


def test_serve_wires_taskloop(
    tmp_volume: pathlib.Path,
    cfg,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WP3: _serve constructs the TaskLoop, replays task state ONCE before the
    gateway app is built, logs the replay counts, starts the loop, and stops it
    on server shutdown (stop is safe even when start never ran is taskloop's
    own contract, covered in WP2 tests). WP2: the SchedulerEngine constructs
    after taskloop.start, restores + starts before the gateway app is built,
    and stops between taskloop.stop and bus.aclose."""
    from bob_harness.supervisor import _serve

    events = _drive_serve(monkeypatch)
    with caplog.at_level(logging.INFO, logger="bob_harness.supervisor"):
        assert asyncio.run(_serve(cfg)) == 0
    import bob_harness.scheduler as scheduler_module
    import bob_harness.taskloop as taskloop_module

    loop = taskloop_module.TaskLoop.instances[0]
    scheduler = scheduler_module.SchedulerEngine.instances[0]
    assert loop.replay_calls == 1
    assert loop.started and loop.stopped
    assert scheduler.restored and scheduler.started and scheduler.stopped
    assert scheduler.cfg_arg is cfg
    names = [name for _, name in events]
    assert names == [
        "taskloop.replay",
        "taskloop.start",
        "scheduler.restore",
        "scheduler.start",
        "create_app",
        "serve",
        "taskloop.stop",
        "scheduler.stop",
        "bus.aclose",
    ]
    assert names.index("scheduler.start") > names.index("taskloop.start")
    assert names.index("scheduler.stop") > names.index("taskloop.stop")
    assert names.index("scheduler.stop") < names.index("bus.aclose")
    assert events[names.index("create_app")][0] is cfg
    assert events[0][0] is loop  # replay recorded on the constructed loop
    assert (
        "tasks replayed: requeued=2 failed_restarted=1 gate_restored=4 deps_waiting=5"
        in caplog.text
    )
    assert "scheduler restored: restored=1 misfire_skipped=0" in caplog.text


def test_serve_stops_taskloop_before_bus_close(
    tmp_volume: pathlib.Path,
    cfg,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WP3 shutdown order: taskloop.stop() awaited before bus.aclose() (bot stop
    precedes both when a bot exists — here bot is None so only the taskloop/bus
    pair is observable)."""
    from bob_harness.supervisor import _serve

    events = _drive_serve(monkeypatch)
    assert asyncio.run(_serve(cfg)) == 0
    names = [name for _, name in events]
    assert names.index("serve") < names.index("taskloop.stop")
    assert names.index("taskloop.stop") < names.index("bus.aclose")


def test_serve_skips_scheduler_when_disabled_or_failed(
    tmp_volume: pathlib.Path,
    cfg,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """WP2: scheduler.enabled=False means no engine is constructed at all (the
    ctor-failure path is covered by test_serve_survives_scheduler_ctor_failure);
    the boot + shutdown order matches the pre-scheduler shape (no scheduler.*
    events anywhere), leaving the taskloop/bus pair untouched."""
    import bob_harness.scheduler as scheduler_module
    from bob_harness.supervisor import _serve

    disabled = cfg.model_copy(
        update={"scheduler": cfg.scheduler.model_copy(update={"enabled": False})}
    )
    events = _drive_serve(monkeypatch)
    assert asyncio.run(_serve(disabled)) == 0
    assert scheduler_module.SchedulerEngine.instances == []
    names = [name for _, name in events]
    assert not any(name.startswith("scheduler.") for name in names)
    assert names == [
        "taskloop.replay",
        "taskloop.start",
        "create_app",
        "serve",
        "taskloop.stop",
        "bus.aclose",
    ]


def test_serve_survives_scheduler_ctor_failure(
    tmp_volume: pathlib.Path,
    cfg,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """WP2: a SchedulerEngine constructor that raises must NEVER block boot —
    the warning path keeps scheduler_ None so no restore/start events fire,
    the gateway still builds + serves, and shutdown proceeds normally."""
    import bob_harness.scheduler as scheduler_module
    from bob_harness.supervisor import _serve

    class _ExplodingScheduler:
        def __init__(self, *args, **kwargs) -> None:
            raise RuntimeError("scheduler ctor boom")

    events = _drive_serve(monkeypatch)
    fake_engine = scheduler_module.SchedulerEngine
    monkeypatch.setattr(scheduler_module, "SchedulerEngine", _ExplodingScheduler)
    with caplog.at_level(logging.WARNING, logger="bob_harness.supervisor"):
        assert asyncio.run(_serve(cfg)) == 0
    assert "scheduler startup failed: scheduler ctor boom" in caplog.text
    assert fake_engine.instances == []
    names = [name for _, name in events]
    assert not any(name.startswith("scheduler.") for name in names)
    assert names == [
        "taskloop.replay",
        "taskloop.start",
        "create_app",
        "serve",
        "taskloop.stop",
        "bus.aclose",
    ]


def test_import_supervisor_does_not_import_taskloop() -> None:
    """WP3: importing bob_harness.supervisor (and --check) stays taskloop-free; the
    import lives lazily inside _serve, mirroring the gateway lazy-import."""
    package_root = pathlib.Path(__file__).resolve().parents[1]
    code = "import bob_harness.supervisor,sys; print('bob_harness.taskloop' in sys.modules)"
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=package_root,
        env={**os.environ, "PYTHONPATH": str(package_root)},
        check=True,
    )
    assert result.stdout.strip() == "False"


def test_import_supervisor_does_not_import_scheduler() -> None:
    """WP2: importing bob_harness.supervisor (and --check) stays scheduler-free
    (bob_harness.scheduler pulls apscheduler; heavy imports belong inside _serve)."""
    package_root = pathlib.Path(__file__).resolve().parents[1]
    code = (
        "import bob_harness.supervisor,sys; "
        "print(any(m.startswith('bob_harness.scheduler') for m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=package_root,
        env={**os.environ, "PYTHONPATH": str(package_root)},
        check=True,
    )
    assert result.stdout.strip() == "False"


def test_attach_file_log_writes_harness_records(
    cfg: HarnessConfig, supervisor_module: types.ModuleType
) -> None:
    """D7: root logging mirrors into <data_dir>/logs/bob-harness.log (idempotent)."""
    supervisor_module.ensure_data_tree(cfg)
    handler = supervisor_module.attach_file_log(cfg)
    try:
        logging.getLogger("bob_harness.pipelines").warning("proof-line-123")
        handler.flush()
        text = (pathlib.Path(cfg.storage.data_dir) / "logs" / "bob-harness.log").read_text()
        assert "proof-line-123" in text and "bob_harness.pipelines" in text
        assert supervisor_module.attach_file_log(cfg) is handler  # idempotent
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()


def test_attach_file_log_idempotent_with_relative_data_dir(
    cfg: HarnessConfig,
    supervisor_module: types.ModuleType,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """baseFilename is absolute: a relative data_dir must still match on re-attach."""
    monkeypatch.chdir(tmp_path)
    storage = cfg.storage.model_copy(update={"data_dir": "relvol"})
    rel_cfg = cfg.model_copy(update={"storage": storage})
    supervisor_module.ensure_data_tree(rel_cfg)
    handler = supervisor_module.attach_file_log(rel_cfg)
    try:
        assert supervisor_module.attach_file_log(rel_cfg) is handler
    finally:
        for extra in [h for h in logging.getLogger().handlers if h is not handler]:
            if getattr(extra, "baseFilename", "").endswith("relvol/logs/bob-harness.log"):
                logging.getLogger().removeHandler(extra)
                extra.close()
        logging.getLogger().removeHandler(handler)
        handler.close()


def _stub_serve(monkeypatch: pytest.MonkeyPatch, order: list[str]) -> None:
    import bob_harness.supervisor as supervisor_mod

    def _ui_warned() -> bool:
        return any("BOB_HARNESS_UI_PASSWORD" in r.getMessage() for r in seen)

    seen: list[logging.LogRecord] = []
    handler = logging.Handler()
    handler.emit = seen.append  # type: ignore[method-assign]
    logging.getLogger("bob_harness.supervisor").addHandler(handler)
    monkeypatch.setattr(handler, "level", logging.DEBUG)

    async def fake_serve(cfg) -> int:
        order.append("serve" + ("+warned" if _ui_warned() else ""))
        logging.getLogger("bob_harness.supervisor").removeHandler(handler)
        return 0

    def fake_attach(cfg):
        order.append("attach_file_log" + ("+warned" if _ui_warned() else ""))

    monkeypatch.setattr(supervisor_mod, "_serve", fake_serve)
    monkeypatch.setattr(supervisor_mod, "attach_file_log", fake_attach)


def test_main_warns_when_ui_password_unset(
    tmp_volume: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Task 25 D2: no BOB_HARNESS_UI_PASSWORD -> the harness still boots and
    logs ONE warning, after the file log is attached (so it reaches it)."""
    monkeypatch.delenv("BOB_HARNESS_UI_PASSWORD")
    order: list[str] = []
    _stub_serve(monkeypatch, order)
    with caplog.at_level(logging.WARNING, logger="bob_harness.supervisor"):
        assert main(["--config", str(_write_check_config(tmp_path))]) == 0
    warnings = [r for r in caplog.records if "BOB_HARNESS_UI_PASSWORD" in r.getMessage()]
    assert len(warnings) == 1 and warnings[0].levelno == logging.WARNING
    # The warning lands AFTER attach_file_log (so it reaches the file log).
    assert order == ["attach_file_log", "serve+warned"]


def test_main_no_ui_warning_when_password_set(
    tmp_volume: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _stub_serve(monkeypatch, [])
    with caplog.at_level(logging.DEBUG):
        assert main(["--config", str(_write_check_config(tmp_path))]) == 0
    assert "BOB_HARNESS_UI_PASSWORD" not in caplog.text
    from tests.conftest import UI_PASSWORD

    assert UI_PASSWORD not in caplog.text


def test_main_warns_when_yaml_ui_password_empty(
    tmp_volume: pathlib.Path,
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A YAML ``ui.password: ""`` is "not configured" for both the app and
    the supervisor warning (one shared helper)."""
    monkeypatch.delenv("BOB_HARNESS_UI_PASSWORD")
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        'api_key: "${BOB_HARNESS_API_KEY}"\nui:\n  password: ""\n', encoding="utf-8"
    )
    _stub_serve(monkeypatch, [])
    with caplog.at_level(logging.WARNING, logger="bob_harness.supervisor"):
        assert main(["--config", str(config_file)]) == 0
    assert "BOB_HARNESS_UI_PASSWORD" in caplog.text
