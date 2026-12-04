"""Task 28 e2e: theme switch on the React dashboard (ports the task-27 contract).

``system`` (default) follows the emulated OS colour scheme live; ``light`` /
``dark`` override it. The choice lives in the ``bob_harness_theme`` cookie
(1 year, ``SameSite=Lax``, readable by the head script), survives reload,
new pages and logout, and is honoured by ``/login``.
"""
from __future__ import annotations

import time

import pytest

pytestmark = pytest.mark.browser

COOKIE = "bob_harness_theme"
DARK_BG = "rgb(31, 33, 37)"
DARK_FG = "rgb(214, 215, 219)"
LIGHT_BG = "rgb(255, 255, 255)"
SELECT = "[data-testid=theme-select]"


def _theme(pg) -> str:
    return pg.evaluate("document.documentElement.dataset.theme")


def _mode(pg) -> str:
    return pg.evaluate("document.documentElement.dataset.themeMode")


def _dark_class(pg) -> bool:
    return pg.evaluate("document.documentElement.classList.contains('dark')")


def _wait_theme(pg, theme: str) -> None:
    pg.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")


def _body_bg(pg) -> str:
    return pg.eval_on_selector("body", "e => getComputedStyle(e).backgroundColor")


def _body_fg(pg) -> str:
    return pg.eval_on_selector("body", "e => getComputedStyle(e).color")


def _cookie(pg) -> dict | None:
    return next((c for c in pg.context.cookies() if c["name"] == COOKIE), None)


def _pick(pg, mode: str) -> None:
    pg.select_option(SELECT, mode)
    pg.wait_for_function(f"document.documentElement.dataset.themeMode === '{mode}'")


def _reload(pg) -> None:
    pg.reload()
    pg.wait_for_selector("[data-testid=home-page]")


def _frames(pg) -> None:
    pg.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def test_system_default_follows_os_dark(themed_page) -> None:
    pg = themed_page("dark")
    assert _theme(pg) == "dark" and _mode(pg) == "system"
    assert _dark_class(pg)
    assert _body_bg(pg) == DARK_BG
    assert _body_fg(pg) == DARK_FG
    assert pg.input_value(SELECT) == "system"
    assert _cookie(pg) is None  # nothing written until the user picks


def test_system_default_follows_os_light(themed_page) -> None:
    pg = themed_page("light")
    assert _theme(pg) == "light" and _mode(pg) == "system"
    assert not _dark_class(pg)
    assert _body_bg(pg) == LIGHT_BG


def test_pick_light_under_os_dark_persists_and_ignores_os(themed_page) -> None:
    pg = themed_page("dark")
    _pick(pg, "light")
    assert _theme(pg) == "light" and not _dark_class(pg)
    assert _body_bg(pg) == LIGHT_BG
    cookie = _cookie(pg)
    assert cookie and cookie["value"] == "light"
    assert cookie["path"] == "/" and cookie["sameSite"] == "Lax"
    assert not cookie["httpOnly"]
    assert abs(cookie["expires"] - (time.time() + 31536000)) < 300

    _reload(pg)
    assert _theme(pg) == "light" and _mode(pg) == "light"
    assert pg.input_value(SELECT) == "light"
    assert _body_bg(pg) == LIGHT_BG

    # OS flips while the user forced light: stays light. This is a negative
    # check (nothing to wait FOR): two animation frames give the head
    # script's matchMedia change listener time to run and repaint, so a
    # wrong flip to dark would be visible by the assertion below.
    pg.emulate_media(color_scheme="light")
    _frames(pg)
    pg.emulate_media(color_scheme="dark")
    _frames(pg)
    assert _theme(pg) == "light" and not _dark_class(pg)

    # a new page in the same browser context keeps the choice
    other = pg.context.new_page()
    other.goto(pg.url)
    other.wait_for_selector("[data-testid=home-page]")
    assert _theme(other) == "light" and other.input_value(SELECT) == "light"


def test_back_to_system_follows_os_live(themed_page) -> None:
    pg = themed_page("light")
    _pick(pg, "dark")
    assert _theme(pg) == "dark" and _dark_class(pg)
    assert _body_bg(pg) == DARK_BG
    _pick(pg, "system")
    assert _cookie(pg)["value"] == "system"
    _wait_theme(pg, "light")
    pg.emulate_media(color_scheme="dark")
    _wait_theme(pg, "dark")
    assert _dark_class(pg) and _body_bg(pg) == DARK_BG
    pg.emulate_media(color_scheme="light")
    _wait_theme(pg, "light")
    assert not _dark_class(pg)


def test_garbage_cookie_is_system(themed_page) -> None:
    pg = themed_page("dark", theme_cookie="pink")
    assert _mode(pg) == "system" and _theme(pg) == "dark"
    assert pg.input_value(SELECT) == "system"


def test_login_page_honours_cookie(themed_page, ui_server) -> None:
    pg = themed_page("light", theme_cookie="dark", login=False)
    pg.goto(ui_server["base_url"] + "/login")
    pg.wait_for_selector("[data-testid=login-page]")
    assert _theme(pg) == "dark" and _dark_class(pg)
    assert _body_bg(pg) == DARK_BG
    assert _body_fg(pg) == DARK_FG


def test_dark_disabled_button_differs_from_enabled(themed_page, ui_server) -> None:
    pg = themed_page("dark", theme_cookie="dark", login=False)
    pg.goto(ui_server["base_url"] + "/login")
    button = "#login-submit"
    pg.wait_for_selector(button)
    style = "e => { const c = getComputedStyle(e); return [c.opacity, c.color, c.backgroundColor, c.cursor]; }"
    assert pg.is_enabled(button)
    enabled = pg.eval_on_selector(button, style)
    pg.eval_on_selector(button, "e => { e.disabled = true; }")
    # the button has a CSS transition: wait for the disabled look to settle
    pg.wait_for_function(f"getComputedStyle(document.querySelector('{button}')).opacity === '0.5'")
    disabled = pg.eval_on_selector(button, style)
    assert disabled != enabled
    assert float(disabled[0]) < float(enabled[0])


def test_logout_keeps_theme_cookie(themed_page) -> None:
    pg = themed_page("light")
    _pick(pg, "dark")
    pg.click("[data-testid=logout]")
    pg.wait_for_url("**/login")
    assert _cookie(pg)["value"] == "dark"
    assert _theme(pg) == "dark"


def test_pageshow_reapplies_cookie(themed_page, ui_server) -> None:
    # another tab picked dark while this (light) page sat in the bfcache
    pg = themed_page("light")
    assert _theme(pg) == "light"
    pg.context.add_cookies([{"name": COOKIE, "value": "dark", "url": ui_server["base_url"]}])
    pg.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    _wait_theme(pg, "dark")
    assert _mode(pg) == "dark"
    pg.wait_for_function(f"document.querySelector('{SELECT}').value === 'dark'")


def test_no_white_flash_on_dark_load(themed_page, ui_server) -> None:
    """The head script sets the theme before first paint: the very first
    document state already carries the dark class (no light flash)."""
    pg = themed_page("light", theme_cookie="dark", login=False)
    pg.add_init_script(
        "document.addEventListener('readystatechange', () => {"
        " if (document.readyState === 'interactive') window.__firstDark ="
        " document.documentElement.classList.contains('dark'); });"
    )
    pg.goto(ui_server["base_url"] + "/login")
    pg.wait_for_selector("[data-testid=login-page]")
    assert pg.evaluate("window.__firstDark") is True
