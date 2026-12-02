"""Browser tests: harness commands on the web page (UI improvement 2).

The server answers a command with a ``.command-result`` fragment; the page JS
renders it as a ``[harness]`` (ok) / ``[error]`` block and applies its intents
(``data-session-id`` pins, ``data-new-session`` unpins). Nothing here may
reach the router or the adapter.
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor

import pytest

from bob_harness.session_manager import SessionManager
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
    # the session cookie persists: no redirect to /login after a reload.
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
    # no command result block
    assert page.locator("#chatlog .msg-harness, #chatlog .msg-error").all_inner_texts() == []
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


# ----------------------------------------------------------------------
# Task 26: /clear (deletes; the current session's deletion unpins like /new)
# ----------------------------------------------------------------------
def _seed_idle_sessions(cfg, count: int) -> list[str]:
    """Idle web sessions written straight to disk (a second manager, like
    the terminal CLI would): the gateway's /clear scans meta.json."""

    async def _build() -> list[str]:
        manager = SessionManager(cfg)
        ids = []
        for index in range(count):
            session = await manager.get_or_create(title=f"Seeded {index}")
            await session.append_event("user", {"text": "hi", "source": "web"})
            for state in ("routing", "agent_running", "relaying", "idle"):
                await manager.move(session, state)
            ids.append(session.id)
        return ids

    # sync Playwright owns this thread's event loop: build on a worker thread
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, _build()).result()


def test_clear_current_unpins_and_deletes(page, ui_server) -> None:
    first = _first_turn(page)
    _send(page, "/clear")
    block = page.wait_for_selector(f"#chatlog .msg-harness >> text=cleared session {first}")
    assert "new conversation" in block.inner_text()
    page.wait_for_function("document.getElementById('session-id-input').value === ''")
    assert page.inner_text("#session-label") == "no session yet"
    assert _session_dirs(ui_server) == []
    shot(page, "26-clear-current")
    _send(page, "hello again")
    page.wait_for_function(
        f"(function () {{ var v = document.getElementById('session-id-input').value;"
        f" return v !== '' && v !== '{first}'; }})()"
    )
    second = page.input_value("#session-id-input")
    assert second != first
    page.wait_for_selector("#chatlog .msg-response")
    assert _session_dirs(ui_server) == [second]
    assert ui_server["adapter"].specs[-1].resume_ref is None


def test_clear_status_lists_cleared_ids(page, ui_server, cfg) -> None:
    seeded = _seed_idle_sessions(cfg, 2)
    _send(page, "/clear idle")
    block = page.wait_for_selector("#chatlog .msg-harness >> text=cleared 2 idle sessions")
    text = block.inner_text()
    assert all(sid in text for sid in seeded)
    assert "new conversation" not in text  # nothing was pinned
    assert _session_dirs(ui_server) == []
    assert ui_server["adapter"].specs == []
    shot(page, "26-clear-status")


def test_clear_unknown_target_is_an_error(page, ui_server) -> None:
    _send(page, "/clear foo")
    block = page.wait_for_selector(
        "#chatlog .msg-error >> text=unknown session id or status: foo"
    )
    assert "statuses: agent_failed, archived, created, failed, idle" in block.inner_text()
    assert ui_server["adapter"].specs == []
    assert page.input_value("#session-id-input") == ""
    shot(page, "26-clear-error")


def test_help_lists_clear(page, ui_server) -> None:
    _send(page, "/help")
    block = page.wait_for_selector("#chatlog .msg-harness >> text=commands:")
    assert "/clear [id|status]" in block.inner_text()
    assert ui_server["adapter"].specs == []
    shot(page, "26-help-clear")
