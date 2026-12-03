"""Task 27: web UI theme switch (system / light / dark, cookie-persisted)."""

from __future__ import annotations

import re

from bob_harness.gateway.theme import (
    THEME_COOKIE,
    THEME_CSS,
    THEME_HEAD_JS,
    THEME_MODES,
    THEME_SWITCH_HTML,
)

PALETTE_VARS = (
    "--bg", "--fg", "--header-rule", "--border", "--pane-bg", "--muted", "--ts",
    "--rule", "--router", "--response", "--info-bg", "--info-edge", "--info-fg",
    "--tool", "--streaming", "--link", "--link-visited", "--error", "--harness",
    "--banner-bg", "--banner-edge", "--banner-fg", "--notice-bg", "--notice-edge",
    "--notice-fg", "--input-bg", "--input-fg",
)

# Today's light colours (pre-task-27 literals) — light must stay identical.
LIGHT_VALUES = {
    "--bg": "#ffffff", "--fg": "#1b1b1f", "--header-rule": "#333", "--border": "#bbb",
    "--pane-bg": "#fafafa", "--muted": "#666", "--ts": "#888", "--rule": "#e5e7eb",
    "--router": "#0b57a4", "--response": "#11693e", "--info-bg": "#f3f4f6",
    "--info-edge": "#9ca3af", "--info-fg": "#555", "--tool": "#6b21a8",
    "--streaming": "#888", "--error": "#b91c1c", "--harness": "#b45309",
    "--banner-bg": "#fde68a", "--banner-edge": "#b45309",
    "--notice-bg": "#fde68a", "--notice-edge": "#b45309",
}


def _block(css: str, selector: str) -> str:
    start = css.index(selector + " {")
    return css[start:css.index("}", start)]


def _vars(block: str) -> dict[str, str]:
    return {m.group(1): m.group(2).strip()
            for m in re.finditer(r"(--[\w-]+)\s*:\s*([^;]+);", block)}


def test_cookie_name_and_modes() -> None:
    assert THEME_COOKIE == "bob_harness_theme"
    assert THEME_MODES == ("system", "light", "dark")


def test_css_blocks_and_color_scheme() -> None:
    assert ":root {" in THEME_CSS
    assert ':root[data-theme="dark"]' in THEME_CSS
    assert "color-scheme: light" in _block(THEME_CSS, ":root")
    assert "color-scheme: dark" in _block(THEME_CSS, ':root[data-theme="dark"]')


def test_every_palette_var_in_both_blocks() -> None:
    light = _vars(_block(THEME_CSS, ":root"))
    dark = _vars(_block(THEME_CSS, ':root[data-theme="dark"]'))
    for name in PALETTE_VARS:
        assert name in light, f"light misses {name}"
        assert name in dark, f"dark misses {name}"


def test_light_values_unchanged() -> None:
    light = _vars(_block(THEME_CSS, ":root"))
    for name, value in LIGHT_VALUES.items():
        assert light[name] == value, name
    # Banner / notice text inherited the body colour before task 27.
    assert light["--banner-fg"] == "var(--fg)"
    assert light["--notice-fg"] == "var(--fg)"


def test_control_and_link_rules_scoped_to_dark() -> None:
    # Light keeps browser-default controls and links: every rule that styles
    # a/input/button/select must sit under :root[data-theme="dark"].
    for selectors, _body in re.findall(r"([^{}]+)\{([^{}]*)\}", THEME_CSS):
        for sel in re.split(r",(?![^()]*\))", selectors):  # top-level commas only
            sel = sel.strip()
            if re.search(r"(^|[\s(,])(a|input|button|select)\b", sel):
                assert sel.startswith(':root[data-theme="dark"]'), sel


def test_dark_disabled_controls_are_dimmed() -> None:
    m = re.search(r':root\[data-theme="dark"\] :is\(input, button, select\):disabled'
                  r"\s*\{([^}]*)\}", THEME_CSS)
    assert m, "dark :disabled rule missing"
    assert "opacity" in m.group(1) and "var(--muted)" in m.group(1)


def test_dark_is_not_pure_black_or_white() -> None:
    dark = _vars(_block(THEME_CSS, ':root[data-theme="dark"]'))
    assert dark["--bg"].lower() not in ("#000", "#000000")
    assert dark["--fg"].lower() not in ("#fff", "#ffffff")


def test_head_js_contract() -> None:
    for needle in ("prefers-color-scheme: dark", "bob_harness_theme", "Max-Age=31536000",
                   "SameSite=Lax", 'addEventListener("change"', "addListener",
                   "window.bobTheme"):
        assert needle in THEME_HEAD_JS, needle
    for banned in ("localStorage", "sessionStorage", "innerHTML", "://"):
        assert banned not in THEME_HEAD_JS, banned


def test_switch_html() -> None:
    assert 'id="theme-select"' in THEME_SWITCH_HTML
    assert 'aria-label="colour theme"' in THEME_SWITCH_HTML
    assert 'autocomplete="off"' in THEME_SWITCH_HTML
    for mode in THEME_MODES:
        assert f'<option value="{mode}">{mode}</option>' in THEME_SWITCH_HTML


# --- Task 2: wiring into the gateway page and the login page ----------------

_HEX = re.compile(r"#[0-9a-fA-F]{3,6}\b(?![-\w])")


def _pages() -> dict[str, str]:
    from bob_harness.gateway.login_page import LOGIN_PAGE
    from bob_harness.gateway.ui import PAGE

    return {"PAGE": PAGE, "LOGIN_PAGE": LOGIN_PAGE}


def _own_style(page: str) -> str:
    style = page[page.index("<style>") + len("<style>"):page.index("</style>")]
    assert THEME_CSS in style
    return style.replace(THEME_CSS, "")


def test_pages_embed_theme_constants_in_order() -> None:
    for name, page in _pages().items():
        assert THEME_CSS in page, name
        assert THEME_HEAD_JS in page, name
        head_js = page.index(THEME_HEAD_JS)
        assert head_js < page.index("<style>") < page.index("<body"), name
        assert head_js > page.index("<head>"), name


def test_switch_only_on_gateway_page_header() -> None:
    pages = _pages()
    page = pages["PAGE"]
    header = page[page.index("<header>"):page.index("</header>")]
    assert 'id="theme-select"' in header
    for mode in THEME_MODES:
        assert f'<option value="{mode}">{mode}</option>' in header
    assert "bobTheme.set" in page and "bobTheme.mode()" in page
    assert "theme-select" not in pages["LOGIN_PAGE"]


def test_page_styles_use_variables_only() -> None:
    for name, page in _pages().items():
        own = _own_style(page)
        values = re.findall(r":\s*([^;{}]+);", own)
        hits = [v for v in values if _HEX.search(v) or re.search(r"\b(rgba?|hsla?)\(", v)]
        assert not hits, (name, hits)
        assert "var(--" in own, name
        assert "background: var(--bg)" in own and "color: var(--fg)" in own, name


def test_page_controls_keep_browser_colours() -> None:
    # Control colours belong to THEME_CSS's dark-only rules; the pages' own
    # input/button/select rules set layout only (light = browser defaults).
    for name, page in _pages().items():
        own = _own_style(page)
        for selectors, body in re.findall(r"([^{}]+)\{([^{}]*)\}", own):
            if re.search(r"(^|[\s,>+~])(input|button|select)\b", selectors):
                assert not re.search(r"(^|[\s;])(color|background(-color)?)\s*:", body), (
                    name, selectors.strip(), body)


def test_head_js_built_from_constants() -> None:
    import json

    assert "var NAME = " + json.dumps(THEME_COOKIE) in THEME_HEAD_JS
    assert "var MODES = " + json.dumps(list(THEME_MODES)) in THEME_HEAD_JS


def test_head_js_reapplies_on_pageshow() -> None:
    # bfcache restore / back-forward after another tab changed the cookie.
    assert 'addEventListener("pageshow"' in THEME_HEAD_JS


def test_page_switch_wiring_is_guarded_and_synced_on_pageshow() -> None:
    from bob_harness.gateway.ui import PAGE

    assert "if (window.bobTheme && themeSelect)" in PAGE
    assert 'window.addEventListener("pageshow"' in PAGE
