"""Task 28 e2e: the Jobs page — rows from ``GET /api/schedule`` and the detail
sheet from ``GET /api/schedule/{id}`` (cron expression verbatim, 6-field with
seconds; payload summary; last runs). Script arguments never appear."""
from __future__ import annotations

from tests.ui_browser.conftest import settle_animations, shot

ROWS = "[data-testid=job-row]"
SHEET = "[data-testid=job-sheet]"


def _open_jobs(page, base_url: str) -> None:
    page.goto(base_url + "/jobs")
    page.wait_for_function(f"document.querySelectorAll('{ROWS}').length === 3")


def test_rows(page, ui_server) -> None:
    _open_jobs(page, ui_server["base_url"])
    daily = page.locator(ROWS, has_text="daily-report").inner_text()
    assert "spawn_agent" in daily and "cron" in daily
    hourly = page.locator(ROWS, has_text="AAAAAAAA").inner_text()
    assert "drop_task" in hourly and "interval" in hourly
    shot(page, "jobs")


def test_open_detail_shows_cron_and_payload(page, ui_server) -> None:
    _open_jobs(page, ui_server["base_url"])
    page.locator(ROWS, has_text="daily-report").click()
    page.wait_for_selector(f"{SHEET} [data-testid=job-runs] [data-testid=state-badge]")
    text = page.inner_text(SHEET)
    assert "0 0 9 * * *" in text
    assert "hermes" in text
    assert "write the daily report" in text
    assert "argv" not in text
    assert page.locator(f"{SHEET} [data-testid=job-runs] tbody tr").count() == 2
    settle_animations(page, SHEET)
    shot(page, "jobs-detail")


def test_run_script_detail_hides_arguments(page, ui_server) -> None:
    _open_jobs(page, ui_server["base_url"])
    page.locator(ROWS, has_text="BBBBBBBB").click()
    page.wait_for_selector(f"{SHEET} [data-testid=job-payload]")
    payload = page.inner_text(f"{SHEET} [data-testid=job-payload]")
    assert "backup.sh" in payload
    assert "600 s" in payload
    text = page.inner_text(SHEET)
    for secret in ("/opt/data/scripts", "--token", "s3cr3t", "argv"):
        assert secret not in text


def test_interval_job_detail(page, ui_server) -> None:
    _open_jobs(page, ui_server["base_url"])
    page.locator(ROWS, has_text="AAAAAAAA").click()
    page.wait_for_selector(f"{SHEET} [data-testid=job-field-schedule]")
    assert "every 3600 s" in page.inner_text(f"{SHEET} [data-testid=job-field-schedule]")
    assert "hourly tick" in page.inner_text(SHEET)
