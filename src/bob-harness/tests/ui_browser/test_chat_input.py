import pytest

pytestmark = pytest.mark.browser


def test_page_loads_and_logs_in(page) -> None:
    assert page.locator("#chat-form").is_visible()
