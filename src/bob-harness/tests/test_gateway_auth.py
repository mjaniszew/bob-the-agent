"""Task 25: web UI login page (username/password from env) replaces the
window.prompt API-key popup; the password never leaves the server."""
from __future__ import annotations

import base64
import json
import logging

from fastapi.testclient import TestClient

from bob_harness.config import load_config
from tests.conftest import UI_PASSWORD, UI_USER
from bob_harness.gateway.ui_sessions import UiSessionStore
from tests.test_gateway_app import API_KEY, make_app, wait_idle

COOKIE = "bob_harness_session"


def _client(cfg):
    app, *_ = make_app(cfg)
    return TestClient(app, follow_redirects=False)


def _store_of(client) -> UiSessionStore:
    """The app's UiSessionStore (exposed on ``app.state``)."""
    return client.app.state.ui_sessions


def _login(client):
    return client.post("/api/login", json={"username": UI_USER, "password": UI_PASSWORD})


def test_root_redirects_to_login_when_unauthenticated(tmp_volume, cfg):
    with _client(cfg) as client:
        r = client.get("/")
        assert r.status_code == 303 and r.headers["location"] == "/login"


def test_login_route_serves_the_spa(tmp_volume, cfg):
    """Task 28: /login is the SPA index (the React LoginPage renders the
    username/password form); never a browser auth popup."""
    with _client(cfg) as client:
        r = client.get("/login")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
        assert 'id="root"' in r.text
        assert "window.prompt" not in r.text
        assert "www-authenticate" not in r.headers  # never a browser auth popup


def test_credential_login_opens_chat(tmp_volume, cfg):
    with _client(cfg) as client:
        r = _login(client)
        assert r.status_code == 200 and r.json() == {"ok": True}
        sc = r.headers["set-cookie"].lower()
        assert "httponly" in sc and "samesite=lax" in sc and "path=/" in sc
        page = client.get("/")
        assert page.status_code == 200 and 'id="root"' in page.text
        assert client.get("/api/sessions").status_code == 200
        assert client.get("/login").headers.get("location") == "/"


def test_credential_login_form_encoded_redirects_to_chat(tmp_volume, cfg):
    """No-JS browsers post the login form natively: success lands on the chat
    page via 303 (not a raw JSON document)."""
    with _client(cfg) as client:
        r = client.post("/api/login", data={"username": UI_USER, "password": UI_PASSWORD})
        assert r.status_code == 303 and r.headers["location"] == "/"
        assert "httponly" in r.headers["set-cookie"].lower()
        assert client.get("/").status_code == 200


def test_json_credential_login_keeps_json_answer(tmp_volume, cfg):
    with _client(cfg) as client:
        r = _login(client)
        assert r.status_code == 200 and r.json() == {"ok": True}


def test_non_string_credentials_rejected(tmp_volume, cfg):
    with _client(cfg) as client:
        for body in ({"username": UI_USER, "password": 123},
                     {"username": ["admin"], "password": UI_PASSWORD},
                     {"username": UI_USER, "password": None},
                     {"username": UI_USER, "password": {"$ne": ""}}):
            assert client.post("/api/login", json=body).status_code == 401, body
        assert client.cookies.get(COOKIE) is None


def test_wrong_credentials_rejected(tmp_volume, cfg):
    with _client(cfg) as client:
        for body in ({"username": UI_USER, "password": "nope"},
                     {"username": "eve", "password": UI_PASSWORD},
                     {"username": UI_USER}, {"password": UI_PASSWORD}, {}):
            assert client.post("/api/login", json=body).status_code == 401, body
        assert client.cookies.get(COOKIE) is None
        assert client.get("/").status_code == 303


def test_api_key_login_still_works_for_automation(tmp_volume, cfg):
    with _client(cfg) as client:
        assert client.post("/api/login", json={"api_key": API_KEY}).status_code == 200
        assert client.get("/").status_code == 200


def test_x_api_key_header_still_opens_page(tmp_volume, cfg):
    with _client(cfg) as client:
        assert client.get("/", headers={"X-API-Key": API_KEY}).status_code == 200


def test_unconfigured_password_disables_ui_login(tmp_volume, monkeypatch):
    monkeypatch.delenv("BOB_HARNESS_UI_PASSWORD")
    with _client(load_config()) as client:
        assert client.get("/login").status_code == 200  # the SPA shows the hint
        assert client.get("/api/login/status").json() == {"configured": False}
        assert client.post("/api/login", json={"username": "admin", "password": ""}).status_code == 503


def test_password_change_invalidates_sessions(tmp_volume, monkeypatch, cfg):
    with _client(cfg) as client:
        _login(client)
        old = client.cookies.get(COOKIE)
    monkeypatch.setenv("BOB_HARNESS_UI_PASSWORD", "rotated-pass")
    with _client(load_config()) as client:
        client.cookies.set(COOKIE, old)
        assert client.get("/").status_code == 303


def test_session_survives_gateway_restart(tmp_volume, cfg):
    with _client(cfg) as client:
        _login(client)
        token = client.cookies.get(COOKIE)
    with _client(load_config()) as client:
        client.cookies.set(COOKIE, token)
        assert client.get("/").status_code == 200


def test_logout_revokes_server_side(tmp_volume, cfg):
    with _client(cfg) as client:
        _login(client)
        token = client.cookies.get(COOKIE)
        r = client.post("/api/logout", json={})
        assert r.status_code == 200
        sc = r.headers["set-cookie"].lower()
        assert "max-age=0" in sc or 'bob_harness_session=""' in sc
        client.cookies.set(COOKIE, token)  # replaying the old cookie must fail
        assert client.get("/").status_code == 303


def test_cookie_is_opaque_random(tmp_volume, cfg):
    with _client(cfg) as a, _client(cfg) as b:
        _login(a)
        _login(b)
        ta, tb = a.cookies.get(COOKIE), b.cookies.get(COOKIE)
    assert ta != tb and len(ta) >= 43
    assert "." not in ta  # not a JWT (header.payload.signature)
    for secret in (UI_PASSWORD, API_KEY):
        assert secret not in ta
        decoded = base64.urlsafe_b64decode(ta + "=" * (-len(ta) % 4))
        assert secret.encode() not in decoded


def test_password_never_in_any_response(tmp_volume, cfg):
    """Sweep every route (bodies + headers incl. Set-Cookie) across a full
    flow, including failures and harness commands."""
    seen: list[str] = []

    def grab(r):
        seen.append(r.text)
        seen.append(json.dumps(dict(r.headers)))
        return r

    with _client(cfg) as client:
        grab(client.get("/"))
        grab(client.get("/login"))
        grab(client.get("/api/login/status"))
        grab(client.post("/api/login", json={"username": UI_USER, "password": "wrong"}))
        grab(client.post("/api/login", content=b"{bad json", headers={"content-type": "application/json"}))
        grab(client.post("/api/login", content=b"x", headers={"content-type": "text/plain"}))
        grab(_login(client))
        grab(client.get("/"))
        grab(client.get("/login"))
        for cmd in ("/status", "/help", "/sessions"):
            grab(client.post("/api/chat", json={"text": cmd}))
        for path in ("/api/sessions", "/api/tasks", "/materials", "/healthz",
                     "/api/overview", "/api/skills"):
            grab(client.get(path))
        # a normal chat turn creates a session: its transcript route too
        turn = grab(client.post("/api/chat", json={"text": "fix the bug"}))
        assert turn.status_code == 200
        session_id = turn.json()["session_id"]
        wait_idle(client, session_id)
        grab(client.get(f"/api/session/{session_id}"))
        # storage failure while issuing a session -> 503, nothing echoed
        store = _store_of(client)

        def boom() -> None:
            raise OSError("disk full")

        original_save = store._save
        store._save = boom
        failed = grab(_login(client))
        assert failed.status_code == 503
        store._save = original_save
        grab(client.post("/api/logout", json={}))
    # unconfigured password: the 503 credential path
    with _client(cfg.model_copy(update={"ui": cfg.ui.model_copy(update={"password": None})})) as client:
        grab(client.get("/login"))
        grab(client.get("/api/login/status"))
        r = grab(client.post("/api/login", json={"username": UI_USER, "password": UI_PASSWORD}))
        assert r.status_code == 503
    blob = "\n".join(seen)
    assert UI_PASSWORD not in blob
    assert API_KEY not in blob


def test_password_never_logged(tmp_volume, cfg, caplog):
    caplog.set_level(logging.DEBUG)
    with _client(cfg) as client:
        client.post("/api/login", json={"username": UI_USER, "password": "wrong-" + UI_PASSWORD})
        _login(client)
        client.post("/api/logout", json={})
    assert UI_PASSWORD not in caplog.text


def test_logout_requires_json_content_type(tmp_volume, cfg):
    """CSRF: a cross-site form POST cannot log the user out."""
    with _client(cfg) as client:
        _login(client)
        token = client.cookies.get(COOKIE)
        r = client.post("/api/logout", data={"x": "1"})
        assert r.status_code == 415
        assert "set-cookie" not in r.headers
        client.cookies.set(COOKIE, token)
        assert client.get("/").status_code == 200


def test_relogin_revokes_previous_session(tmp_volume, cfg):
    with _client(cfg) as client:
        _login(client)
        token_a = client.cookies.get(COOKIE)
        _login(client)
        token_b = client.cookies.get(COOKIE)
        assert token_a != token_b
        client.cookies.clear()  # send exactly one cookie per request
        client.cookies.set(COOKIE, token_a)
        assert client.get("/").status_code == 303
        client.cookies.clear()
        client.cookies.set(COOKIE, token_b)
        assert client.get("/").status_code == 200
