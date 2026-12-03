"""Task 28 e2e: app shell — collapsible sidebar, navigation, footer."""
from __future__ import annotations

import pytest

from tests.ui_browser.conftest import shot

PAGES = [
    ("home", "/", "Home"),
    ("chat", "/chat", "Chat"),
    ("tasks", "/tasks", "Tasks"),
    ("jobs", "/jobs", "Jobs"),
    ("skills", "/skills", "Skills"),
]


def _sidebar_width(pg) -> float:
    return pg.locator("[data-testid=sidebar]").bounding_box()["width"]


def _wait_width(pg, predicate) -> float:
    # the width transition is 200 ms; poll until it settles
    for _ in range(40):
        width = _sidebar_width(pg)
        if predicate(width):
            return width
        pg.wait_for_timeout(50)
    return _sidebar_width(pg)


def test_every_nav_item_navigates(page, ui_server) -> None:
    base = ui_server["base_url"]
    for key, path, title in [*PAGES[1:], PAGES[0]]:
        page.click(f"[data-testid=nav-{key}]")
        page.wait_for_selector(f"[data-testid={key}-page]")
        assert page.url.rstrip("/") == (base + path).rstrip("/")
        assert page.inner_text("[data-testid=page-title]") == title
        assert page.get_attribute(f"[data-testid=nav-{key}]", "data-active") == "true"


def test_direct_route_load(page, ui_server) -> None:
    page.goto(ui_server["base_url"] + "/skills")
    page.wait_for_selector("[data-testid=skills-page]")
    assert page.inner_text("[data-testid=page-title]") == "Skills"


def test_collapse_expand_and_persist(page) -> None:
    page.wait_for_selector("[data-testid=nav-home]")
    expanded = _sidebar_width(page)
    assert expanded > 150
    assert page.locator("[data-testid=nav-home]").inner_text().strip().upper() == "HOME"

    page.click("[data-testid=sidebar-toggle]")
    collapsed = _wait_width(page, lambda w: w <= 64)
    assert collapsed <= 64
    for key, _, _ in PAGES:
        nav = page.locator(f"[data-testid=nav-{key}]")
        assert nav.locator("svg").first.is_visible()  # icon stays
        label = nav.locator("[data-testid=nav-label]")
        assert label.count() == 0 or not label.is_visible() or label.bounding_box()["width"] < 1
    page.hover("[data-testid=nav-tasks]")
    tooltip = page.locator("[data-slot=tooltip-content]")
    tooltip.first.wait_for()
    assert "Tasks" in tooltip.first.inner_text()

    page.reload()
    page.wait_for_selector("[data-testid=nav-home]")
    assert _wait_width(page, lambda w: w <= 64) <= 64  # survives reload

    page.click("[data-testid=sidebar-toggle]")
    assert _wait_width(page, lambda w: w > 150) > 150
    page.reload()
    page.wait_for_selector("[data-testid=nav-home]")
    assert _wait_width(page, lambda w: w > 150) > 150


def test_footer_system_box_theme_user_version(page) -> None:
    box = page.locator("[data-testid=system-box]")
    box.wait_for()
    page.wait_for_function(
        "() => document.querySelector('[data-testid=gateway-status]')?.textContent.includes('Running')"
    )
    assert page.inner_text("[data-testid=active-sessions]").strip() == "0"
    assert page.locator("[data-testid=theme-select]").is_visible()
    assert page.locator("[data-testid=user-name]").inner_text().strip() == "admin"
    assert page.locator("[data-testid=logout]").is_visible()
    assert page.locator("[data-testid=version]").inner_text().strip().startswith("v")


@pytest.mark.parametrize("key,path", [(k, p) for k, p, _ in PAGES if k != "chat"])
def test_page_content_fills_free_width(page, ui_server, key: str, path: str) -> None:
    """Non-chat pages have no sessions panel: the page spans the viewport
    minus the sidebar (±4 px), with the sidebar expanded and collapsed."""
    page.goto(ui_server["base_url"] + path)
    page.wait_for_selector(f"[data-testid={key}-page]")
    viewport = page.viewport_size["width"]
    for collapsed in (False, True):
        if collapsed:
            page.click("[data-testid=sidebar-toggle]")
            _wait_width(page, lambda w: w <= 64)
        else:
            _wait_width(page, lambda w: w > 150)
        sidebar = _sidebar_width(page)
        box = page.locator(f"[data-testid={key}-page]").bounding_box()
        assert abs(box["x"] - sidebar) <= 4, (key, collapsed, box, sidebar)
        assert abs(box["width"] - (viewport - sidebar)) <= 4, (key, collapsed, box, sidebar)
    assert page.evaluate("document.documentElement.scrollWidth") <= viewport  # no horizontal scroll


@pytest.mark.parametrize("scheme", ["dark", "light"])
def test_layout_screenshots(themed_page, scheme: str) -> None:
    pg = themed_page(color_scheme=scheme)
    pg.wait_for_function(
        "() => document.querySelector('[data-testid=gateway-status]')?.textContent.includes('Running')"
    )
    assert pg.evaluate("document.documentElement.dataset.theme") == scheme
    shot(pg, "home-layout")
    pg.click("[data-testid=sidebar-toggle]")
    _wait_width(pg, lambda w: w <= 64)
    shot(pg, "sidebar-collapsed")
