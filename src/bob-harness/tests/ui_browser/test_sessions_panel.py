"""Task 28 e2e: the chat's right sessions panel + session commands (ports
test_session_commands of the removed htmx page).

Continue = ``/session "<id>"`` (log cleared, header + replayed history),
New chat = ``/new`` (unpinned); the panel collapses to one expand icon and
the state persists in ``localStorage["bob.sessionsPanel"]``.
"""
from __future__ import annotations

import re

from tests.ui_browser.conftest import (
    HERMES_SESSION_REF,
    delay_chat_answers,
    SEEDED_SESSIONS,
    block_types,
    open_chat,
    send,
    shot,
)

LOG = "#chat-log"
TS = re.compile(r"^\d\d:\d\d:\d\d$")
ROWS = "[data-testid=session-row]"


def _session_dirs(ui_server) -> list:
    root = ui_server["manager"].sessions_root
    return sorted(p.name for p in root.iterdir() if p.is_dir()) if root.exists() else []


def _label(page) -> str:
    return page.inner_text("[data-testid=session-label]")


def _pinned(page) -> str:
    match = re.search(r"[A-Z2-7]{8}", _label(page))
    return match.group(0) if match else ""


def _first_turn(page) -> str:
    send(page, "hi bob")
    page.wait_for_selector(f"{LOG} .msg-response")
    sid = _pinned(page)
    assert sid
    return sid


def _wait_rows(page, n: int) -> None:
    page.wait_for_function(f"document.querySelectorAll('{ROWS}').length === {n}")


def test_panel_lists_seeded_sessions_newest_first(page, ui_server, seeded_sessions) -> None:
    open_chat(page, ui_server["base_url"])
    _wait_rows(page, 3)
    rows = page.locator(ROWS)
    titles = [rows.nth(i).locator("[data-testid=session-title]").inner_text() for i in range(3)]
    assert titles == [title for title, _ in SEEDED_SESSIONS]
    assert "10m ago" in rows.nth(0).inner_text()
    assert "2d ago" in rows.nth(2).inner_text()
    assert "idle" in rows.nth(0).inner_text()
    assert "3 sessions" in page.inner_text("[data-testid=status-line]")
    assert page.locator("[data-testid=sessions-new]").is_visible()
    assert page.locator("[data-testid=sessions-refresh]").is_visible()


def test_refresh_picks_up_a_new_session(page, ui_server, seeded_sessions) -> None:
    open_chat(page, ui_server["base_url"])
    _wait_rows(page, 3)
    sid = _first_turn(page)
    page.click("[data-testid=sessions-refresh]")
    _wait_rows(page, 4)
    current = page.locator(f"{ROWS}[data-current=true]")
    assert current.count() == 1
    assert current.get_attribute("data-session-id") == sid


def test_continue_dialog_cancel_and_continue(page, ui_server, seeded_sessions) -> None:
    open_chat(page, ui_server["base_url"])
    _wait_rows(page, 3)
    target = seeded_sessions[1]
    row = page.locator(f"{ROWS}[data-session-id=\"{target}\"]")

    row.click()
    dialog = page.locator("[role=alertdialog]")
    dialog.wait_for()
    assert "Continue session" in dialog.inner_text()
    assert "Seeded beta" in dialog.inner_text()
    page.click("[data-testid=continue-cancel]")
    dialog.wait_for(state="hidden")
    assert block_types(page) == []
    assert "no session" in _label(page)

    row.click()
    page.wait_for_selector("[role=alertdialog][data-state=open]")
    page.wait_for_function(  # the open animation has finished
        "document.getAnimations().every(a => a.playState !== 'running')"
    )
    shot(page, "sessions-dialog")
    page.click("[data-testid=continue-confirm]")
    page.wait_for_selector(f"{LOG} .msg-response")
    page.wait_for_function("document.activeElement && document.activeElement.id === 'chat-text'")
    types = block_types(page)
    assert types[0] == "harness"
    assert page.locator(f"{LOG} .msg-harness .body").first.inner_text().startswith(f"resumed session {target}")
    assert page.locator(f"{LOG} .msg-user .body").all_inner_texts() == ["question for Seeded beta"]
    assert page.locator(f"{LOG} .msg-router .body").all_inner_texts() == ["Seeded beta"]
    assert page.locator(f"{LOG} .msg-response .body").all_inner_texts() == ["answer for Seeded beta"]
    assert target in _label(page)
    page.wait_for_selector(f"{ROWS}[data-current=true][data-session-id=\"{target}\"]")
    assert ui_server["adapter"].specs == []
    shot(page, "sessions-continued")


def test_new_chat_unpins(page, ui_server) -> None:
    open_chat(page, ui_server["base_url"])
    first = _first_turn(page)
    page.click("[data-testid=sessions-new]")
    page.wait_for_selector(f"{LOG} .msg-harness >> text=new conversation")
    assert "no session" in _label(page)
    assert "stream: off" in page.inner_text("[data-testid=status-line]")
    send(page, "hello again")
    page.wait_for_function(
        f"(() => {{ const m = document.querySelector('[data-testid=session-label]').textContent"
        f".match(/[A-Z2-7]{{8}}/); return m && m[0] !== '{first}'; }})()"
    )
    second = _pinned(page)
    page.wait_for_function(f"document.querySelectorAll('{LOG} .msg-response').length >= 2")
    assert sorted([first, second]) == _session_dirs(ui_server)
    assert ui_server["adapter"].specs[-1].resume_ref is None


def test_typed_session_command_resumes_and_continues(page, ui_server) -> None:
    open_chat(page, ui_server["base_url"])
    sid = _first_turn(page)
    open_chat(page, ui_server["base_url"])  # reload: unpinned
    assert "no session" in _label(page)
    send(page, f'/session "{sid}"')
    page.wait_for_selector(f"{LOG} .msg-harness >> text=resumed session {sid}")
    page.wait_for_selector(f"{LOG} .msg-response")
    assert sid in _label(page)
    # the replay uses the live format: recorded HH:MM:SS, footer split off
    assert page.locator(f"{LOG} .msg-user .body").all_inner_texts() == ["hi bob"]
    for ts in page.locator(f"{LOG} [data-testid=msg] .ts").all_inner_texts():
        assert TS.match(ts), ts
    assert "Resume this session" not in page.inner_text(f"{LOG} .msg-response")
    assert page.locator(f"{LOG} .msg-info").count() == 1
    finals = page.locator(f"{LOG} .msg-response").count()
    send(page, "again")
    page.wait_for_function(f"document.querySelectorAll('{LOG} .msg-response').length > {finals}")
    specs = ui_server["adapter"].specs
    assert len(specs) == 2
    assert specs[-1].resume_ref == HERMES_SESSION_REF
    assert _session_dirs(ui_server) == [sid]


def test_session_switch_then_immediate_send(page, ui_server) -> None:
    # The /session POST is held in the browser: the prompt must already be
    # locked while it is pending (and stay locked through the replay), so
    # the immediate "again" can only go out after the history landed.
    open_chat(page, ui_server["base_url"])
    sid = _first_turn(page)
    posts: list[str] = []
    page.on("request", lambda r: posts.append(r.post_data or "") if r.url.endswith("/api/chat") else None)
    delay_chat_answers(page, 0.8)
    send(page, f"/session {sid}")
    # locked while the POST is still held (0.8 s), i.e. before any replay
    page.wait_for_selector("#chat-text[readonly]", timeout=500)
    assert len(posts) == 1
    send(page, "again")  # fill waits until the prompt is editable again
    page.wait_for_function(f"document.querySelectorAll('{LOG} .msg-info').length >= 2")
    assert page.locator(f"{LOG} .msg-user .body").all_inner_texts() == ["hi bob", "again"]
    for cls in ("msg-router", "msg-response", "msg-info"):
        assert page.locator(f"{LOG} .{cls}").count() == 2, cls
    assert page.locator(f"{LOG} .msg-harness >> text=resumed session").count() == 1
    types = block_types(page)
    assert types[0] == "harness"
    assert types.index("user") < types.index("response") < len(types) - 1 - types[::-1].index("user")


def test_sessions_command_lists_without_routing(page, ui_server) -> None:
    open_chat(page, ui_server["base_url"])
    sid = _first_turn(page)
    open_chat(page, ui_server["base_url"])  # reload: unpinned
    runs = len(ui_server["adapter"].specs)
    send(page, "/sessions")
    block = page.wait_for_selector(f"{LOG} .msg-harness")
    text = block.inner_text()
    assert sid in text and "Casual greeting" in text
    assert page.input_value("#chat-text") == ""
    assert len(ui_server["adapter"].specs) == runs
    assert _session_dirs(ui_server) == [sid]


def test_clear_status_lists_cleared_ids(page, ui_server, seeded_sessions) -> None:
    open_chat(page, ui_server["base_url"])
    send(page, "/clear idle")
    block = page.wait_for_selector(f"{LOG} .msg-harness >> text=cleared 3 idle sessions")
    text = block.inner_text()
    assert all(sid in text for sid in seeded_sessions)
    assert "new conversation" not in text  # nothing was pinned
    assert _session_dirs(ui_server) == []
    assert ui_server["adapter"].specs == []


def test_clear_unknown_target_is_an_error(page, ui_server) -> None:
    open_chat(page, ui_server["base_url"])
    send(page, "/clear foo")
    block = page.wait_for_selector(f"{LOG} .msg-error >> text=unknown session id or status: foo")
    assert "statuses: agent_failed, archived, created, failed, idle" in block.inner_text()
    assert ui_server["adapter"].specs == []
    assert "no session" in _label(page)


def test_clear_current_unpins_and_deletes(page, ui_server) -> None:
    open_chat(page, ui_server["base_url"])
    first = _first_turn(page)
    send(page, "/clear")
    block = page.wait_for_selector(f"{LOG} .msg-harness >> text=cleared session {first}")
    assert "new conversation" in block.inner_text()
    assert "no session" in _label(page)
    assert _session_dirs(ui_server) == []


def test_collapse_leaves_only_expand_icon_and_persists(page, ui_server, seeded_sessions) -> None:
    open_chat(page, ui_server["base_url"])
    _wait_rows(page, 3)
    panel = page.locator("[data-testid=sessions-panel]")
    assert panel.get_attribute("data-state") == "expanded"
    page.click("[data-testid=sessions-collapse]")
    page.locator("[data-testid=sessions-expand]").wait_for()
    assert panel.get_attribute("data-state") == "collapsed"
    assert page.locator(ROWS).count() == 0
    assert page.locator("[data-testid=sessions-new]").count() == 0
    assert page.locator("[data-testid=sessions-collapse]").count() == 0
    assert page.evaluate("localStorage.getItem('bob.sessionsPanel')") == "false"
    open_chat(page, ui_server["base_url"])
    page.locator("[data-testid=sessions-expand]").wait_for()
    assert panel.get_attribute("data-state") == "collapsed"
    page.click("[data-testid=sessions-expand]")
    _wait_rows(page, 3)
    assert panel.get_attribute("data-state") == "expanded"
