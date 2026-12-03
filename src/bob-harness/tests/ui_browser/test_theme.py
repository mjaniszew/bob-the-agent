"""Browser tests: web UI theme switch (task 27).

``system`` (default) follows the emulated OS colour scheme live, ``light`` /
``dark`` override it; the choice lives in the ``bob_harness_theme`` cookie
(1 year, ``SameSite=Lax``), survives reload / new pages / logout and is
honoured by ``/login``. Light must keep the pre-task-27 colours exactly.
"""

import time

import pytest

from tests.ui_browser.conftest import shot

pytestmark = pytest.mark.browser

COOKIE = "bob_harness_theme"
DARK_BG = "rgb(31, 33, 37)"
DARK_FG = "rgb(214, 215, 219)"


def _theme(pg) -> str:
    return pg.evaluate("document.documentElement.dataset.theme")


def _mode(pg) -> str:
    return pg.evaluate("document.documentElement.dataset.themeMode")


def _wait_theme(pg, theme: str) -> None:
    pg.wait_for_function(f"document.documentElement.dataset.theme === '{theme}'")


def _style(pg, selector: str, prop: str) -> str:
    return pg.eval_on_selector(selector, f"e => getComputedStyle(e).getPropertyValue('{prop}')")


def _cookie(pg) -> dict | None:
    return next((c for c in pg.context.cookies() if c["name"] == COOKIE), None)


def _pick(pg, mode: str) -> None:
    pg.select_option("#theme-select", mode)
    pg.wait_for_function(f"document.documentElement.dataset.themeMode === '{mode}'")


def _reload(pg) -> None:
    pg.reload()
    pg.wait_for_selector("#chat-form")


def _turn(pg, text: str = "hi bob") -> None:
    pg.fill("#chat-text", text)
    pg.click("#chat-form button[type=submit]")
    pg.wait_for_function("document.querySelectorAll('#chatlog .msg-info').length >= 1")


def test_system_default_os_light(themed_page) -> None:
    pg = themed_page("light")
    assert _theme(pg) == "light" and _mode(pg) == "system"
    assert pg.input_value("#theme-select") == "system"
    assert _style(pg, "body", "color") == "rgb(27, 27, 31)"
    assert _style(pg, "body", "background-color") == "rgb(255, 255, 255)"
    assert _cookie(pg) is None  # nothing written until the user picks


def test_system_default_os_dark(themed_page) -> None:
    pg = themed_page("dark")
    assert _theme(pg) == "dark" and _mode(pg) == "system"
    bg = _style(pg, "body", "background-color")
    fg = _style(pg, "body", "color")
    assert bg == DARK_BG and bg != "rgb(0, 0, 0)"
    assert fg == DARK_FG and fg != "rgb(255, 255, 255)"
    _turn(pg)
    pg.wait_for_function("document.getElementById('sessions').textContent.length > 2")
    shot(pg, "27-system-dark")


def test_system_follows_live_os_change(themed_page) -> None:
    pg = themed_page("light")
    assert _theme(pg) == "light"
    pg.emulate_media(color_scheme="dark")
    _wait_theme(pg, "dark")
    assert _style(pg, "body", "background-color") == DARK_BG
    pg.emulate_media(color_scheme="light")
    _wait_theme(pg, "light")


def test_pick_dark_under_os_light_persists(themed_page) -> None:
    pg = themed_page("light")
    _pick(pg, "dark")
    assert _theme(pg) == "dark"
    cookie = _cookie(pg)
    assert cookie and cookie["value"] == "dark"
    assert cookie["path"] == "/" and cookie["sameSite"] == "Lax"
    assert not cookie["httpOnly"]
    assert abs(cookie["expires"] - (time.time() + 31536000)) < 300
    _reload(pg)
    assert _theme(pg) == "dark" and _mode(pg) == "dark"
    assert pg.input_value("#theme-select") == "dark"


def _frames(pg) -> None:
    pg.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def test_picked_mode_ignores_os_change(themed_page) -> None:
    pg = themed_page("light")
    _pick(pg, "light")
    pg.emulate_media(color_scheme="dark")
    _frames(pg)
    assert _theme(pg) == "light" and _mode(pg) == "light"


def test_pick_light_under_os_dark_persists(themed_page) -> None:
    pg = themed_page("dark")
    _pick(pg, "light")
    assert _theme(pg) == "light"
    assert _cookie(pg)["value"] == "light"
    _reload(pg)
    assert _theme(pg) == "light" and pg.input_value("#theme-select") == "light"
    other = pg.context.new_page()
    other.goto(pg.url)
    other.wait_for_selector("#chat-form")
    assert _theme(other) == "light" and other.input_value("#theme-select") == "light"


def test_pick_system_after_dark_follows_os(themed_page) -> None:
    pg = themed_page("light")
    _pick(pg, "dark")
    _pick(pg, "system")
    assert _cookie(pg)["value"] == "system"
    assert _mode(pg) == "system" and pg.input_value("#theme-select") == "system"
    assert _theme(pg) == "light"
    pg.emulate_media(color_scheme="dark")
    _wait_theme(pg, "dark")


def test_garbage_cookie_is_system(themed_page) -> None:
    pg = themed_page("dark", theme_cookie="pink")
    assert _mode(pg) == "system" and _theme(pg) == "dark"
    assert pg.input_value("#theme-select") == "system"


def test_login_page_honours_cookie(themed_page, ui_server) -> None:
    pg = themed_page("light", theme_cookie="dark", login=False)
    pg.goto(ui_server["base_url"] + "/login")
    pg.wait_for_selector("#login-form")
    assert _theme(pg) == "dark" and _mode(pg) == "dark"
    assert _style(pg, "body", "background-color") == DARK_BG
    assert pg.locator("#theme-select").count() == 0
    shot(pg, "27-login-dark")


# Pre-task-27 literals (selector, property, expected computed value).
LIGHT_EXPECTED = [
    ("body", "color", "rgb(27, 27, 31)"),
    ("body", "background-color", "rgb(255, 255, 255)"),
    ("header", "border-bottom-color", "rgb(51, 51, 51)"),
    (".pane", "border-top-color", "rgb(187, 187, 187)"),
    (".panecols", "background-color", "rgb(250, 250, 250)"),
    ("#session-label", "color", "rgb(102, 102, 102)"),
    ("#chatlog .msg", "border-bottom-color", "rgb(229, 231, 235)"),
    ("#chatlog .msg .ts", "color", "rgb(136, 136, 136)"),
    ("#chatlog .msg-user .tag", "color", "rgb(27, 27, 31)"),
    ("#chatlog .msg-router .tag", "color", "rgb(11, 87, 164)"),
    ("#chatlog .msg-response .tag", "color", "rgb(17, 105, 62)"),
    ("#chatlog .msg-info", "background-color", "rgb(243, 244, 246)"),
    ("#chatlog .msg-info", "border-left-color", "rgb(156, 163, 175)"),
    ("#chatlog .msg-info .tag", "color", "rgb(85, 85, 85)"),
    ("#chatlog .msg-error .tag", "color", "rgb(185, 28, 28)"),
    ("#fallback-banner", "background-color", "rgb(253, 230, 138)"),
    ("#fallback-banner", "border-top-color", "rgb(180, 83, 9)"),
    ("#fallback-banner", "color", "rgb(27, 27, 31)"),
]


def test_light_colours_unchanged(themed_page) -> None:
    pg = themed_page("dark", theme_cookie="light")  # forced light beats OS dark
    assert _theme(pg) == "light"
    _turn(pg)
    pg.fill("#chat-text", "/foo")
    pg.click("#chat-form button[type=submit]")
    pg.wait_for_selector("#chatlog .msg-error")
    pg.eval_on_selector("#fallback-banner", "e => { e.style.display = 'block'; }")
    for selector, prop, expected in LIGHT_EXPECTED:
        assert _style(pg, selector, prop) == expected, (selector, prop)
    # light keeps browser-default controls: no author background on buttons
    assert _style(pg, "#logout", "background-color") != "rgb(42, 45, 50)"
    pg.wait_for_function("document.getElementById('sessions').textContent.length > 2")
    shot(pg, "27-light")


def test_dark_full_page_and_disabled_controls(themed_page) -> None:
    pg = themed_page("light", theme_cookie="dark")
    _turn(pg)
    pg.wait_for_function("document.getElementById('sessions').textContent.length > 2")
    assert _style(pg, "#chatlog .msg-router .tag", "color") == "rgb(122, 167, 214)"
    assert _style(pg, "#logout", "background-color") == "rgb(42, 45, 50)"
    shot(pg, "27-dark")
    send = "#chat-form button[type=submit]"
    enabled = (_style(pg, send, "color"), _style(pg, send, "opacity"))
    pg.eval_on_selector(send, "e => { e.disabled = true; }")
    disabled = (_style(pg, send, "color"), _style(pg, send, "opacity"))
    assert disabled != enabled
    assert disabled == ("rgb(154, 158, 166)", "0.6")


def test_switch_screenshot(themed_page) -> None:
    pg = themed_page("light", theme_cookie="dark")
    pg.focus("#theme-select")
    shot(pg, "27-switch-open")  # headless chromium does not paint the native popup


def test_logout_keeps_theme_cookie(themed_page) -> None:
    pg = themed_page("light")
    _pick(pg, "dark")
    pg.click("#logout")
    pg.wait_for_url("**/login")
    assert _cookie(pg)["value"] == "dark"
    assert _theme(pg) == "dark"


def test_pageshow_reapplies_cookie(themed_page, ui_server) -> None:
    # Another tab picked dark while this page (light) sat in the bfcache.
    pg = themed_page("light")
    assert _theme(pg) == "light"
    pg.context.add_cookies([{"name": COOKIE, "value": "dark", "url": ui_server["base_url"]}])
    pg.evaluate("window.dispatchEvent(new PageTransitionEvent('pageshow', {persisted: true}))")
    assert _theme(pg) == "dark" and _mode(pg) == "dark"
    assert pg.input_value("#theme-select") == "dark"
