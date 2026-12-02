"""SessionManager.delete: validated, busy-safe, registry-evicting session removal."""

from __future__ import annotations

import json

import pytest

from bob_harness.errors import ConfigError, SessionBusyError
from bob_harness.session import BUSY_STATES
from bob_harness.session_manager import SessionManager


async def _idle(manager: SessionManager, channel: str | None = None):
    session = await manager.get_or_create(channel_handle=channel)
    await session.append_event("user", {"text": "hi"})
    for state in ("routing", "agent_running", "relaying", "idle"):
        await manager.move(session, state)
    return session


def test_busy_states_constant() -> None:
    assert BUSY_STATES == frozenset({"routing", "agent_running", "relaying"})


def test_session_busy_error_is_not_a_value_error() -> None:
    """Gateway ``except ValueError`` -> 404 paths must never swallow busy."""
    exc = SessionBusyError("ABCDEFGH", "routing")
    assert isinstance(exc, ConfigError) and not isinstance(exc, ValueError)
    assert exc.session_id == "ABCDEFGH" and exc.state == "routing"
    assert str(exc) == "session ABCDEFGH is busy (routing)"


async def test_delete_removes_dir_and_registry(cfg) -> None:
    manager = SessionManager(cfg)
    session = await _idle(manager)
    manager.delete(session.id)
    assert not (manager.sessions_root / session.id).exists()
    with pytest.raises(ValueError, match="unknown session id"):
        await manager.get_or_create(session.id)


@pytest.mark.parametrize("bad", ["../etc", "abc", "ABCD234", "ABCD23456", "ABCD234!", ""])
def test_delete_rejects_malformed_ids(cfg, bad) -> None:
    with pytest.raises(ValueError, match="invalid session id"):
        SessionManager(cfg).delete(bad)


def test_delete_unknown_id(cfg) -> None:
    with pytest.raises(ValueError, match="unknown session id"):
        SessionManager(cfg).delete("ABCDEFGH")


async def test_delete_refuses_busy_cached_session(cfg) -> None:
    """Only the cached instance says busy (disk meta rewritten to idle)."""
    manager = SessionManager(cfg)
    session = await manager.get_or_create()
    await manager.move(session, "routing")
    meta_path = session.meta_path
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["state"] = "idle"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(SessionBusyError) as info:
        manager.delete(session.id)
    assert info.value.state == "routing"
    assert (manager.sessions_root / session.id / "meta.json").is_file()


async def test_delete_refuses_busy_on_disk(cfg) -> None:
    """Another process (fresh manager = empty registry) sees a mid-run meta."""
    writer = SessionManager(cfg)
    session = await writer.get_or_create()
    await writer.move(session, "routing")
    await writer.move(session, "agent_running")
    with pytest.raises(SessionBusyError):
        SessionManager(cfg).delete(session.id)
    assert (writer.sessions_root / session.id / "meta.json").is_file()


async def test_delete_does_not_follow_symlinked_dir(cfg, tmp_path) -> None:
    manager = SessionManager(cfg)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "meta.json").write_text('{"state": "idle"}', encoding="utf-8")
    manager.sessions_root.mkdir(parents=True, exist_ok=True)
    (manager.sessions_root / "ABCDEFGH").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        manager.delete("ABCDEFGH")
    assert (outside / "meta.json").is_file()


async def test_deleted_cached_session_never_recreates_dir(cfg) -> None:
    manager = SessionManager(cfg)
    session = await _idle(manager)
    manager.delete(session.id)
    await session.append_event("user", {"text": "late write"})  # warning, no-op
    session.rename("late rename")
    session.set_channel("discord:2")
    await session.set_agent_ref("hermes", "ref")
    assert not (manager.sessions_root / session.id).exists()


async def test_cached_session_deleted_by_other_process_is_evicted(cfg) -> None:
    gateway = SessionManager(cfg)
    session = await _idle(gateway, channel="discord:1")
    SessionManager(cfg).delete(session.id)  # the terminal CLI's own manager
    with pytest.raises(ValueError, match="unknown session id"):
        await gateway.get_or_create(session.id)
    assert gateway.find_by_channel("discord:1") is None
    fresh = await gateway.get_or_create(channel_handle="discord:1")
    assert fresh.id != session.id
    # the evicted reference is tombstoned: a late write never re-creates it
    assert session.deleted
    await session.append_event("user", {"text": "late write"})
    assert not (gateway.sessions_root / session.id).exists()


async def test_find_by_channel_eviction_tombstones(cfg) -> None:
    gateway = SessionManager(cfg)
    session = await _idle(gateway, channel="discord:3")
    SessionManager(cfg).delete(session.id)
    assert gateway.find_by_channel("discord:3") is None
    assert session.deleted
    session.rename("late")
    assert not (gateway.sessions_root / session.id).exists()


def _trash_root(cfg):
    from pathlib import Path

    return Path(cfg.storage.data_dir) / "state" / "trash"


async def test_delete_moves_to_trash_then_removes(cfg) -> None:
    """The dir leaves sessions/ atomically; the trash copy is cleaned up."""
    manager = SessionManager(cfg)
    session = await _idle(manager)
    manager.delete(session.id)
    assert not (manager.sessions_root / session.id).exists()
    trash = _trash_root(cfg)
    assert trash.is_dir() and list(trash.iterdir()) == []


async def test_rename_failure_leaves_session_fully_live(cfg, monkeypatch) -> None:
    """A failed move deletes nothing: the dir is intact, the cached instance
    is NOT tombstoned and the session stays loadable."""
    import bob_harness.session_manager as sm

    manager = SessionManager(cfg)
    session = await _idle(manager)

    def boom(src, dst, *args, **kwargs):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(sm.os, "rename", boom)
    with pytest.raises(OSError, match="Permission denied"):
        manager.delete(session.id)
    monkeypatch.undo()
    assert (manager.sessions_root / session.id / "meta.json").is_file()
    assert not session.deleted
    assert await manager.get_or_create(session.id) is session
    assert (await SessionManager(cfg).get_or_create(session.id)).id == session.id


async def test_trash_cleanup_failure_is_logged_not_raised(cfg, monkeypatch, caplog) -> None:
    """The session already left sessions/: a failing rmtree of the trash copy
    only warns (naming the leftover path); the clear itself succeeded."""
    import bob_harness.session_manager as sm

    manager = SessionManager(cfg)
    session = await _idle(manager)

    def boom(path, *args, **kwargs):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(sm.shutil, "rmtree", boom)
    with caplog.at_level("WARNING", logger="bob_harness.session_manager"):
        manager.delete(session.id)
    assert not (manager.sessions_root / session.id).exists()
    assert session.deleted and session.id not in manager._sessions
    leftovers = list(_trash_root(cfg).iterdir())
    assert len(leftovers) == 1 and leftovers[0].name.startswith(f"{session.id}-")
    assert (leftovers[0] / "meta.json").is_file()
    assert str(leftovers[0]) in caplog.text
    with pytest.raises(ValueError, match="unknown session id"):
        await manager.get_or_create(session.id)
    assert manager.replay()["sessions"] == 0
