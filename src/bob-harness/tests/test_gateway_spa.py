"""Task 28: the gateway serves the React SPA (``gateway/spa.py``).

Every test points ``create_app(spa_dir=...)`` at a fake bundle (the
committed ``tests/fixtures/spa`` or a tmp copy), so pytest never depends on
``scripts/web.sh build``. One test checks the real bundle when it exists.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import bob_harness.gateway as gateway_pkg
from bob_harness.config import load_config
from bob_harness.gateway import spa
from tests.conftest import UI_PASSWORD, UI_USER
from tests.test_gateway_app import FAKE_SPA_DIR, HEADERS, make_app

GATED = ("/", "/chat", "/tasks", "/jobs", "/skills")
INDEX = (FAKE_SPA_DIR / "index.html").read_text(encoding="utf-8")


def _client(cfg, spa_dir: Path | None = None) -> TestClient:
    app, *_ = make_app(cfg, spa_dir=spa_dir if spa_dir is not None else FAKE_SPA_DIR)
    return TestClient(app, follow_redirects=False)


def _login(client: TestClient) -> None:
    resp = client.post("/api/login", json={"username": UI_USER, "password": UI_PASSWORD})
    assert resp.status_code == 200


def _assert_index(resp) -> None:
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert resp.text == INDEX
    assert resp.headers["cache-control"] == "no-store"


def test_default_spa_dir_is_gateway_static_app() -> None:
    assert spa.SPA_DIR == Path(gateway_pkg.__file__).resolve().parent / "static" / "app"


def test_gated_routes_redirect_unauthenticated(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        for path in GATED:
            resp = client.get(path)
            assert resp.status_code == 303, path
            assert resp.headers["location"] == "/login"


def test_gated_routes_serve_index_with_cookie_or_key(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        for path in GATED:
            _assert_index(client.get(path, headers=HEADERS))
        _login(client)
        for path in GATED:
            _assert_index(client.get(path))


def test_login_route(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        resp = client.get("/login")
        _assert_index(resp)
        assert "www-authenticate" not in resp.headers
        _login(client)
        resp = client.get("/login")
        assert resp.status_code == 303 and resp.headers["location"] == "/"


def test_assets_public_with_long_cache(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        resp = client.get("/assets/app-abc.js")
        assert resp.status_code == 200
        assert "javascript" in resp.headers["content-type"]
        assert resp.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert "test fixture bundle" in resp.text
        assert client.get("/assets/missing.js").status_code == 404


def test_assets_no_traversal(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        for path in (
            "/assets/../spa.py",
            "/assets/%2e%2e/index.html",
            "/assets/%2e%2e/%2e%2e/spa.py",
            "/assets/..%2findex.html",
        ):
            resp = client.get(path)
            assert resp.status_code == 404, (path, resp.status_code)
            assert "<div id=\"root\">" not in resp.text


def test_missing_bundle_is_503_with_hint(tmp_volume, cfg, tmp_path: Path) -> None:
    empty = tmp_path / "no-bundle"
    with _client(cfg, spa_dir=empty) as client:
        assert client.get("/").status_code == 303  # auth still first
        for path in GATED:
            resp = client.get(path, headers=HEADERS)
            assert resp.status_code == 503, path
            assert "scripts/web.sh build" in resp.text
        login = client.get("/login")
        assert login.status_code == 503 and "scripts/web.sh build" in login.text
        assert client.get("/assets/app-abc.js").status_code == 404  # never a 500


def test_bundle_rebuilt_while_running_is_picked_up(tmp_volume, cfg, tmp_path: Path) -> None:
    live = tmp_path / "live"
    with _client(cfg, spa_dir=live) as client:
        assert client.get("/", headers=HEADERS).status_code == 503
        shutil.copytree(FAKE_SPA_DIR, live)
        _assert_index(client.get("/", headers=HEADERS))
        assert client.get("/assets/app-abc.js").status_code == 200


def test_old_ui_routes_gone_and_api_404_stays_json(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        assert client.get("/static/htmx.min.js").status_code == 404
        resp = client.get("/api/does-not-exist", headers=HEADERS)
        assert resp.status_code == 404
        assert resp.headers["content-type"].startswith("application/json")
        assert client.get("/chat/extra", headers=HEADERS).status_code == 404


def test_login_status_configured(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        resp = client.get("/api/login/status")  # public: no auth
        assert resp.status_code == 200
        assert resp.json() == {"configured": True}


def test_login_status_unconfigured(tmp_volume, monkeypatch) -> None:
    monkeypatch.delenv("BOB_HARNESS_UI_PASSWORD")
    with _client(load_config()) as client:
        assert client.get("/api/login/status").json() == {"configured": False}


def test_real_bundle_when_built(tmp_volume, cfg) -> None:
    """The real ``scripts/web.sh build`` output served by the default dir."""
    if not (spa.SPA_DIR / "index.html").is_file():
        pytest.skip("web UI not built (scripts/web.sh build)")
    app, *_ = make_app(cfg, spa_dir=None)
    with TestClient(app, follow_redirects=False) as client:
        page = client.get("/", headers=HEADERS)
        assert page.status_code == 200
        assert 'id="root"' in page.text
        match = re.search(r'src="(/assets/[^"]+\.js)"', page.text)
        assert match, "index must reference a hashed /assets/*.js bundle"
        asset = client.get(match.group(1))
        assert asset.status_code == 200
        assert "javascript" in asset.headers["content-type"]


def test_head_on_spa_routes(tmp_volume, cfg) -> None:
    with _client(cfg) as client:
        for path in GATED:
            assert client.head(path).status_code == 303, path
            resp = client.head(path, headers=HEADERS)
            assert resp.status_code == 200, path
            assert resp.headers["cache-control"] == "no-store"
        assert client.head("/login").status_code == 200


def test_missing_bundle_logs_warning_at_startup(tmp_volume, cfg, tmp_path: Path, caplog) -> None:
    import logging

    caplog.set_level(logging.WARNING, logger="bob_harness.gateway")
    make_app(cfg, spa_dir=tmp_path / "no-bundle")
    assert "web UI not built — run scripts/web.sh build" in caplog.text
    caplog.clear()
    make_app(cfg)  # fake bundle present: no warning
    assert "web UI not built" not in caplog.text
