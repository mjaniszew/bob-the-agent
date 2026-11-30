"""Browser tests: harness commands on the web page (UI improvement 2).

The server answers a command with a ``.command-result`` fragment; the page JS
renders it as a ``[harness]`` (ok) / ``[error]`` block and applies its intents
(``data-session-id`` pins, ``data-new-session`` unpins). Nothing here may
reach the router or the adapter.
"""

import pytest

from tests.ui_browser.conftest import HERMES_SESSION_REF, block_types, shot

pytestmark = pytest.mark.browser


def _send(page, text: str) -> None:
    page.fill("#chat-text", text)
    page.click("#chat-form button[type=submit]")


def _first_turn(page) -> str:
    """One full turn; returns the pinned session id."""
    _send(page, "hi bob")
    page.wait_for_selector("#chatlog >> text=Messages:")
    # the final lands one adapter delay after the footer chunk
    page.wait_for_selector("#chatlog .msg-response")
    sid = page.input_value("#session-id-input")
    assert sid
    return sid


def _reload(page) -> None:
    # cookie + sessionStorage persist: no login prompt, no "signed in" line.
    page.reload()
    page.wait_for_selector("#chat-form")


def _session_dirs(ui_server) -> list:
    root = ui_server["manager"].sessions_root
    return sorted(path.name for path in root.iterdir() if path.is_dir()) if root.exists() else []


def test_sessions_lists_without_routing(page, ui_server) -> None:
    sid = _first_turn(page)
    _reload(page)
    runs = len(ui_server["adapter"].specs)
    _send(page, "/sessions")
    result = page.wait_for_selector("#chatlog .msg-harness")
    text = result.inner_text()
    assert sid in text
    assert "Casual greeting" in text
    assert page.input_value("#chat-text") == ""
    # the fragment is the synchronous server answer: nothing ran, nothing will
    assert len(ui_server["adapter"].specs) == runs
    assert _session_dirs(ui_server) == [sid]
    shot(page, "ui2-after-sessions")


def test_session_resume_continues(page, ui_server) -> None:
    sid = _first_turn(page)
    _reload(page)
    assert page.input_value("#session-id-input") == ""
    _send(page, f'/session "{sid}"')
    page.wait_for_selector(f"#chatlog .msg-harness >> text=resumed session {sid}")
    page.wait_for_function(
        f"document.getElementById('session-id-input').value === '{sid}'"
    )
    assert sid in page.inner_text("#session-label")
    assert len(ui_server["adapter"].specs) == 1
    shot(page, "ui2-after-session-resume")
    page.wait_for_selector("#chatlog .msg-response")  # replayed history landed
    finals = page.locator("#chatlog .msg-response").count()
    _send(page, "again")
    # the resumed history already holds a footer: wait for a NEW final line
    page.wait_for_function(
        f"document.querySelectorAll('#chatlog .msg-response').length > {finals}"
    )
    specs = ui_server["adapter"].specs
    assert len(specs) == 2
    assert specs[-1].resume_ref == HERMES_SESSION_REF
    assert _session_dirs(ui_server) == [sid]


def test_unknown_command_not_routed(page, ui_server) -> None:
    _send(page, "/foo")
    page.wait_for_selector("#chatlog .msg-error >> text=unknown command /foo")
    assert ui_server["adapter"].specs == []
    assert _session_dirs(ui_server) == []
    assert page.input_value("#session-id-input") == ""


def test_new_unpins(page, ui_server) -> None:
    first = _first_turn(page)
    _send(page, "/new")
    page.wait_for_selector("#chatlog .msg-harness >> text=new conversation")
    page.wait_for_function("document.getElementById('session-id-input').value === ''")
    assert page.inner_text("#session-label") == "no session yet"
    assert page.inner_text("#stream-status") == "stream: off"
    _send(page, "hello again")
    page.wait_for_function(
        f"(function () {{ var v = document.getElementById('session-id-input').value;"
        f" return v !== '' && v !== '{first}'; }})()"
    )
    second = page.input_value("#session-id-input")
    page.wait_for_function(
        "document.querySelectorAll('#chatlog .msg-response').length >= 2"
    )
    assert sorted([first, second]) == _session_dirs(ui_server)
    assert len(ui_server["adapter"].specs) == 2
    assert ui_server["adapter"].specs[-1].resume_ref is None


def test_path_text_still_routed(page, ui_server) -> None:
    _send(page, "/etc/hosts — what is this?")
    page.wait_for_selector("#chatlog .msg-router")
    # no command result block (only the sign-in notice is a harness block)
    blocks = page.locator("#chatlog .msg-harness, #chatlog .msg-error").all_inner_texts()
    assert [text for text in blocks if "signed in: cookie issued" not in text] == []
    page.wait_for_selector("#chatlog >> text=Messages:")
    assert len(ui_server["adapter"].specs) == 1


def test_session_switch_then_immediate_send(page, ui_server) -> None:
    # /session <current id> right after a turn, then a send without waiting
    # for the history replay: the log shows only the target session, once,
    # and the replayed history comes before the new [you] block.
    sid = _first_turn(page)
    _send(page, f"/session {sid}")
    _send(page, "again")
    page.wait_for_function(
        "Array.from(document.querySelectorAll('#chatlog .msg-user .body'))"
        ".some(e => e.textContent === 'again')"
    )
    page.wait_for_function("document.querySelectorAll('#chatlog .msg-router').length >= 2")
    page.wait_for_function("document.querySelectorAll('#chatlog .msg-info').length >= 2")
    users = page.locator("#chatlog .msg-user .body").all_inner_texts()
    assert users == ["hi bob", "again"]
    for cls in ("msg-router", "msg-response", "msg-info"):
        assert page.locator(f"#chatlog .{cls}").count() == 2, cls
    headers = page.locator("#chatlog .msg-harness >> text=resumed session").count()
    assert headers == 1
    types = block_types(page)
    assert types[0] == "harness"  # the switch header leads the cleared log
    assert types.index("user") < types.index("response") < len(types) - 1 - types[::-1].index("user")


@pytest.mark.parametrize("ui_delay", [0.5], indirect=True)
def test_new_mid_run_retires_streaming_block(page, ui_server) -> None:
    _send(page, "hi bob")
    page.wait_for_selector("#chatlog .msg-streaming")  # the run is mid-stream
    _send(page, "/new")
    page.wait_for_selector("#chatlog .msg-harness >> text=new conversation")
    assert page.locator("#chatlog .msg-streaming").count() == 0
    retired = page.locator("#chatlog .msg-harness >> text=stream interrupted")
    assert retired.count() == 1
    assert "reply not received; see /session history" in retired.inner_text()
    _send(page, "hello again")
    page.wait_for_selector("#chatlog .msg-streaming")
    # the next turn's chunks feed a NEW block placed after the new [you] block
    assert page.evaluate(
        """() => {
          const users = document.querySelectorAll('#chatlog .msg-user');
          const last = users[users.length - 1];
          const s = document.querySelector('#chatlog .msg-streaming');
          return !!(last.compareDocumentPosition(s) & Node.DOCUMENT_POSITION_FOLLOWING);
        }"""
    )
    assert "Yo!" not in retired.inner_text()
