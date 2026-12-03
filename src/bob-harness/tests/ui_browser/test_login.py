"""Task 28 e2e: the SPA login page (real build, headless Chromium)."""
from __future__ import annotations

import pytest

from tests.conftest import UI_PASSWORD, UI_USER
from tests.ui_browser.conftest import shot


def test_wrong_password_shows_inline_error(raw_page, ui_server) -> None:
    raw_page.goto(ui_server["base_url"] + "/")
    raw_page.wait_for_url("**/login")
    raw_page.wait_for_selector("[data-testid=login-page]")
    assert raw_page.locator("[data-sidebar=sidebar]").count() == 0  # no app shell on /login
    raw_page.fill("#username", UI_USER)
    raw_page.fill("#password", "wrong-password")
    raw_page.click("#login-submit")
    error = raw_page.locator("[data-testid=login-error]")
    error.wait_for()
    assert "invalid username or password" in error.inner_text()
    assert raw_page.input_value("#password") == ""  # cleared
    assert raw_page.url.endswith("/login")
    assert raw_page.dialogs == []


def test_login_lands_on_home_and_logout_returns(raw_page, ui_server) -> None:
    base = ui_server["base_url"]
    raw_page.goto(base + "/login")
    raw_page.fill("#username", UI_USER)
    raw_page.fill("#password", UI_PASSWORD)
    raw_page.click("#login-submit")
    raw_page.wait_for_selector("[data-testid=home-page]")
    assert raw_page.url.rstrip("/") == base
    raw_page.click("[data-testid=logout]")
    raw_page.wait_for_url("**/login")
    raw_page.wait_for_selector("#login-submit")
    # The session is really gone: the gated root redirects again.
    raw_page.goto(base + "/")
    raw_page.wait_for_url("**/login")


def test_deep_link_while_logged_out_redirects(raw_page, ui_server) -> None:
    raw_page.goto(ui_server["base_url"] + "/tasks")
    raw_page.wait_for_url("**/login")
    raw_page.wait_for_selector("#login-submit")


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_login_page_follows_os_theme(themed_page, ui_server, scheme: str) -> None:
    pg = themed_page(color_scheme=scheme, login=False)
    pg.goto(ui_server["base_url"] + "/login")
    pg.wait_for_selector("#login-submit")
    assert pg.evaluate("document.documentElement.dataset.theme") == scheme
    assert pg.locator("[data-testid=theme-select]").count() == 0  # no switch on login
    shot(pg, "login")
