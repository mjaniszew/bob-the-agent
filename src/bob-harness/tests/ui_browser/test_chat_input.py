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


def _hold_chat(page) -> list:
    """Intercept POST /api/chat and keep it pending; routes land in the list."""
    held: list = []
    page.route("**/api/chat", lambda route: held.append(route))
    return held


def _wait_held(page, held: list) -> None:
    for _ in range(100):
        if held:
            return
        page.wait_for_timeout(50)
    raise AssertionError("POST /api/chat was never intercepted")


def test_network_error_restores_text(page) -> None:
    page.route("**/api/chat", lambda route: route.abort())
    _send(page, "keep me")
    page.wait_for_selector("#chatlog >> text=request failed")
    assert page.input_value("#chat-text") == "keep me"


def test_input_cleared_before_response(page) -> None:
    held = _hold_chat(page)
    _send(page, "hello bob")
    _wait_held(page, held)
    assert page.input_value("#chat-text") == ""  # request still pending
    held[0].continue_()
    page.wait_for_selector("#chatlog >> text=Casual greeting")


def test_restore_keeps_newly_typed_text(page) -> None:
    held = _hold_chat(page)
    _send(page, "old")
    _wait_held(page, held)
    page.fill("#chat-text", "new")
    held[0].abort()
    page.wait_for_selector("#chatlog >> text=request failed")
    assert page.input_value("#chat-text") == "new"
