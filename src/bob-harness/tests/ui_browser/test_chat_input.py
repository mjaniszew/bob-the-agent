import pytest

from tests.ui_browser.conftest import shot

pytestmark = pytest.mark.browser


def _send(page, text: str) -> None:
    page.fill("#chat-text", text)
    page.click("#chat-form button[type=submit]")


def test_page_loads_and_logs_in(page) -> None:
    assert page.locator("#chat-form").is_visible()


def test_input_cleared_after_send(page) -> None:
    _send(page, "hello bob")
    page.wait_for_selector("#chatlog >> text=Casual greeting")
    assert page.input_value("#chat-text") == ""
    assert page.evaluate("document.activeElement.id") == "chat-text"
    shot(page, "ui1-after-input-cleared")


def test_input_cleared_on_every_send(page) -> None:
    _send(page, "first")
    page.wait_for_selector("#chatlog >> text=Messages:")
    _send(page, "second")
    page.wait_for_function("document.querySelectorAll('#chatlog .route-line, #chatlog .router').length >= 2")
    assert page.input_value("#chat-text") == ""


def test_sent_text_is_echoed_in_log(page) -> None:
    _send(page, "hello bob")
    page.wait_for_selector("#chatlog >> text=[you] hello bob")


def test_failed_send_restores_text(page) -> None:
    # Unknown (but well-formed) session id -> POST /api/chat answers 404.
    page.evaluate("document.getElementById('session-id-input').value = 'AAAAAAAA'")
    _send(page, "keep me")
    page.wait_for_selector("#chatlog >> text=[you] keep me")  # echo: makes this failing-first
    page.wait_for_selector("#chatlog >> text=request failed: 404")
    assert page.input_value("#chat-text") == "keep me"
