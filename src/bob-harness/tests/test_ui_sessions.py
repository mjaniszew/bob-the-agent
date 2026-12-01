import json
import os
import stat

from bob_harness.gateway.ui_sessions import UiSessionStore

FP = "fingerprint-a"


def _store(tmp_path, fp=FP, ttl=3600, now=lambda: 1000.0):
    return UiSessionStore(tmp_path / "state" / "ui_sessions.json", fingerprint=fp, ttl_s=ttl, clock=now)


def test_issue_validate_revoke(tmp_path):
    store = _store(tmp_path)
    token = store.issue("admin")
    assert store.validate(token) is True
    assert store.validate(token + "x") is False
    assert store.validate("") is False
    store.revoke(token)
    assert store.validate(token) is False


def test_tokens_are_random_and_long(tmp_path):
    store = _store(tmp_path)
    a, b = store.issue("admin"), store.issue("admin")
    assert a != b and len(a) >= 43  # token_urlsafe(32)


def test_survives_restart_with_same_fingerprint(tmp_path):
    token = _store(tmp_path).issue("admin")
    assert _store(tmp_path).validate(token) is True


def test_credential_change_drops_all_sessions(tmp_path):
    token = _store(tmp_path).issue("admin")
    assert _store(tmp_path, fp="fingerprint-b").validate(token) is False


def test_expiry(tmp_path):
    clock = [1000.0]
    store = _store(tmp_path, ttl=10, now=lambda: clock[0])
    token = store.issue("admin")
    clock[0] = 1011.0
    assert store.validate(token) is False


def test_store_file_holds_no_secrets(tmp_path):
    store = _store(tmp_path)
    token = store.issue("admin")
    path = tmp_path / "state" / "ui_sessions.json"
    raw = path.read_text()
    assert token not in raw
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    json.loads(raw)  # valid JSON


def test_session_cap_prunes_oldest(tmp_path):
    clock = [1000.0]
    store = _store(tmp_path, now=lambda: clock[0])
    tokens = []
    for _ in range(UiSessionStore.MAX_SESSIONS + 5):
        clock[0] += 1
        tokens.append(store.issue("admin"))
    assert store.validate(tokens[-1]) is True
    assert store.validate(tokens[0]) is False


def test_corrupt_file_starts_empty(tmp_path):
    path = tmp_path / "state" / "ui_sessions.json"
    path.parent.mkdir(parents=True)
    path.write_text("{not json")
    assert _store(tmp_path).validate("anything") is False  # no crash


def test_malformed_entries_are_ignored(tmp_path):
    good = _store(tmp_path).issue("admin")
    path = tmp_path / "state" / "ui_sessions.json"
    data = json.loads(path.read_text())
    data["sessions"].update({
        "a": "not-a-dict",
        "b": {"user": "x"},
        "c": {"user": "x", "exp": "soon"},
        "d": None,
        "e": {"user": "x", "exp": True},
        "f": [1, 2],
    })
    path.write_text(json.dumps(data))
    store = _store(tmp_path)
    assert store.validate(good) is True
    store.issue("admin")  # _prune must not crash on what the file held
    assert set(store._sessions) & {"a", "b", "c", "d", "e", "f"} == set()


def test_issue_rolls_back_when_save_fails(tmp_path, monkeypatch):
    store = _store(tmp_path)
    kept = store.issue("admin")

    def boom() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_save", boom)
    before = dict(store._sessions)
    try:
        store.issue("admin")
    except OSError:
        pass
    else:
        raise AssertionError("issue must re-raise the save failure")
    assert store._sessions == before
    assert store.validate(kept) is True


def test_revoke_rolls_back_when_save_fails(tmp_path, monkeypatch):
    store = _store(tmp_path)
    token = store.issue("admin")

    def boom() -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_save", boom)
    try:
        store.revoke(token)
    except OSError:
        pass
    else:
        raise AssertionError("revoke must re-raise the save failure")
    assert store.validate(token) is True  # memory still matches the file
