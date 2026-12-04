"""Task 28 e2e: the Skills page — one card per seeded skill
(``GET /api/skills``); the search box narrows the grid."""
from __future__ import annotations

from tests.ui_browser.conftest import SEEDED_SKILLS, shot

CARDS = "[data-testid=skill-card]"


def test_cards_and_search(page, ui_server, seeded_skills) -> None:
    page.goto(ui_server["base_url"] + "/skills")
    page.wait_for_function(f"document.querySelectorAll('{CARDS}').length === 3")
    grid = page.inner_text("[data-testid=skills-page]")
    for slug, name, description in SEEDED_SKILLS:
        assert slug in grid and name in grid and description in grid
    assert "3 skills" in page.inner_text("[data-testid=skills-count]")
    shot(page, "skills")
    page.fill("[data-testid=skills-search]", "PDF")
    page.wait_for_function(f"document.querySelectorAll('{CARDS}').length === 1")
    assert "pdf-extract" in page.inner_text(CARDS)
    page.fill("[data-testid=skills-search]", "zzz-nothing")
    page.wait_for_selector("[data-testid=skills-empty]")
