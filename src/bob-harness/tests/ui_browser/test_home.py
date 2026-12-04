"""Task 28 e2e: the Home dashboard (``GET /api/overview``) — stat cards show
the seeded counts (3 sessions, 3 tasks, 3 jobs, 3 skills); the system card
renders real numbers or "n/a", never NaN."""
from __future__ import annotations

from tests.ui_browser.conftest import SEEDED_SKILLS, shot


def _value(page, key: str) -> str:
    return page.inner_text(f"[data-testid=stat-{key}] [data-testid=stat-value]").strip()


def test_home_cards_show_seeded_counts(page, ui_server, seeded_sessions, seeded_tasks, seeded_skills) -> None:
    page.goto(ui_server["base_url"] + "/")  # reload: the seeds landed after login
    page.wait_for_selector("[data-testid=stat-sessions] [data-testid=stat-value]")
    page.wait_for_function(
        "document.querySelector('[data-testid=stat-skills] [data-testid=stat-value]')"
        "?.textContent.trim() === '3'"
    )
    assert _value(page, "sessions") == "3"
    assert _value(page, "tasks") == "3"
    assert _value(page, "jobs") == "3"
    assert _value(page, "skills") == "3"
    chips = page.inner_text("[data-testid=stat-tasks]")
    for state in ("DONE", "WAITING_INPUT", "FAILED"):
        assert state in chips
    skills_card = page.inner_text("[data-testid=skills-card]")
    for _slug, name, _desc in SEEDED_SKILLS:
        assert name in skills_card
    assert page.locator("[data-testid=agents-card]").inner_text().lower().count("hermes") >= 1
    assert "model" in page.inner_text("[data-testid=router-card]").lower()
    shot(page, "home")


def test_home_system_card_has_no_nan(page, ui_server) -> None:
    page.wait_for_selector("[data-testid=system-card] [data-testid=sys-memory]")
    text = page.inner_text("[data-testid=system-card]")
    assert "NaN" not in text
    assert "undefined" not in text
    for key in ("memory", "disk", "load", "rss", "uptime"):
        assert page.locator(f"[data-testid=sys-{key}]").count() == 1


def test_home_view_all_skills_link(page, ui_server, seeded_skills) -> None:
    page.goto(ui_server["base_url"] + "/")
    page.click("[data-testid=skills-view-all]")
    page.wait_for_selector("[data-testid=skills-page]")
    assert page.url.endswith("/skills")
