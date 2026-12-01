"""Browser flow of the web UI login page (raw, not-logged-in contexts)."""
from __future__ import annotations

from tests.conftest import UI_PASSWORD
from tests.test_gateway_app import API_KEY
from tests.ui_browser.conftest import login_through_form, shot


def _fill_and_submit(pg, username: str, password: str) -> None:
    pg.fill("input[name=username]", username)
    pg.fill("input[type=password]", password)
    pg.click("#login-submit")


def test_first_visit_shows_login_page(raw_page, ui_server) -> None:
    pg = raw_page
    pg.goto(ui_server["base_url"] + "/")
    pg.wait_for_url("**/login")
    assert pg.url.endswith("/login")
    assert pg.locator("input[name=username]").is_visible()
    assert pg.locator("input[type=password]").is_visible()
    shot(pg, "25-login-page")
    assert pg.dialogs == []


def test_wrong_password_shows_error(raw_page, ui_server) -> None:
    pg = raw_page
    pg.goto(ui_server["base_url"] + "/login")
    _fill_and_submit(pg, "admin", "wrong-password")
    pg.wait_for_selector("#login-error:not([hidden])")
    assert "Invalid username or password" in pg.inner_text("#login-error")
    assert pg.url.endswith("/login")
    shot(pg, "25-login-error")
    assert pg.dialogs == []


def test_correct_login_opens_chat(raw_page, ui_server) -> None:
    pg = raw_page
    login_through_form(pg, ui_server["base_url"])
    assert pg.url.rstrip("/") == ui_server["base_url"]
    assert pg.locator("#chat-form").is_visible()
    pg.fill("#chat-text", "hi")
    pg.click("#chat-form button[type=submit]")
    pg.wait_for_selector("#chatlog .msg-response")
    shot(pg, "25-logged-in-chat")
    cookies = pg.context.cookies()
    assert cookies
    for cookie in cookies:
        assert UI_PASSWORD not in cookie["value"] and API_KEY not in cookie["value"]
    stored = pg.evaluate("JSON.stringify(localStorage)+JSON.stringify(sessionStorage)+document.cookie")
    assert UI_PASSWORD not in stored and API_KEY not in stored
    assert pg.dialogs == []


def test_logout_returns_to_login(raw_page, ui_server) -> None:
    pg = raw_page
    login_through_form(pg, ui_server["base_url"])
    pg.click("#logout")
    pg.wait_for_url("**/login")
    pg.goto(ui_server["base_url"] + "/")
    pg.wait_for_url("**/login")
    assert pg.url.endswith("/login")
    shot(pg, "25-after-logout")
    assert pg.dialogs == []
