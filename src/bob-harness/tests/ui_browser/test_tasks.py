"""Task 28 e2e: the Tasks page — table rows with state badges, the detail
sheet (``GET /api/task/{id}``) and answering a WAITING_INPUT task through
``POST /api/tasks/answer/{id}`` (the fake taskloop flips it to RUNNING)."""
from __future__ import annotations

from tests.ui_browser.conftest import SEEDED_TASKS, settle_animations, shot

ROWS = "[data-testid=task-row]"
SHEET = "[data-testid=task-sheet]"


def _open_tasks(page, base_url: str) -> None:
    page.goto(base_url + "/tasks")
    page.wait_for_function(f"document.querySelectorAll('{ROWS}').length === {len(SEEDED_TASKS)}")


def _row(page, task_id: str):
    return page.locator(ROWS, has_text=task_id)


def test_rows_and_badges(page, ui_server, seeded_tasks) -> None:
    _open_tasks(page, ui_server["base_url"])
    tones = {"DONE": "ok", "WAITING_INPUT": "waiting", "FAILED": "error"}
    for task_id, state, description, _origin in SEEDED_TASKS:
        row = _row(page, task_id)
        assert description in row.inner_text()
        badge = row.locator("[data-testid=state-badge]")
        assert badge.inner_text() == state
        assert badge.get_attribute("data-tone") == tones[state]
    shot(page, "tasks")


def test_open_detail_sheet(page, ui_server, seeded_tasks) -> None:
    _open_tasks(page, ui_server["base_url"])
    _row(page, "TASKDONE").click()
    page.wait_for_selector(f"{SHEET} [data-testid=task-events] li")
    text = page.inner_text(SHEET)
    assert "Summarise the weekly sales report" in text
    assert "result.md" in text
    assert "transition" in text
    settle_animations(page, SHEET)
    shot(page, "tasks-detail")
    page.keyboard.press("Escape")
    page.wait_for_selector(SHEET, state="detached")


def test_answer_waiting_input_task(page, ui_server, seeded_tasks) -> None:
    _open_tasks(page, ui_server["base_url"])
    _row(page, "TASKWAIT").click()
    page.wait_for_selector(f"{SHEET} [data-testid=answer-input]")
    assert "secret question text" not in page.inner_text(SHEET)  # gate payloads never leave the API
    page.fill(f"{SHEET} [data-testid=answer-input]", "Friday 7pm, 6 people")
    page.click(f"{SHEET} [data-testid=answer-submit]")
    page.wait_for_selector(f"{SHEET} [data-testid=answer-status]:has-text('answer sent')")
    assert ui_server["taskloop"].answers == [("TASKWAIT", "Friday 7pm, 6 people")]
    page.wait_for_function(
        "[...document.querySelectorAll('[data-testid=task-sheet] [data-testid=state-badge]')]"
        ".some(b => b.textContent === 'RUNNING')"
    )


def test_state_filter(page, ui_server, seeded_tasks) -> None:
    _open_tasks(page, ui_server["base_url"])
    page.click("[data-testid=task-filter]")
    page.click("[role=option]:has-text('FAILED')")
    page.wait_for_function(f"document.querySelectorAll('{ROWS}').length === 1")
    assert "TASKFAIL" in page.inner_text(ROWS)
