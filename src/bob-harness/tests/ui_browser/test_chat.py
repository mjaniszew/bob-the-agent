"""Task 28 e2e: the CLI-style chat page (ports test_chat_input +
test_message_format of the removed htmx page).

Every chat message is one ``[data-testid=msg]`` block (``class="msg
msg-<type>"``, ``data-type``) with ``.ts`` / ``.tag`` / ``.body`` children;
an agent reply is split into ``[response]`` + ``[info]``, the route line is
single-sourced from the ``POST /api/chat`` answer and harness command results
are ``[harness]`` / ``[error]`` blocks.
"""
from __future__ import annotations

import re

import pytest

from bob_harness.adapters.base import StreamEvent
from tests.ui_browser.conftest import (
    HERMES_REPLY,
    block_types,
    delay_chat_answers,
    fbs_shot,
    hermes_events,
    open_chat,
    send,
    shot,
)

TS = re.compile(r"^\d\d:\d\d:\d\d$")
LOG = "#chat-log"


def _stable_box(page, selector: str) -> dict:
    """The element's bounding box once two consecutive frames agree
    (width transitions settled)."""
    previous = None
    for _ in range(100):
        box = page.locator(selector).bounding_box()
        if box == previous:
            return box
        previous = box
        page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    raise AssertionError(f"{selector} never settled: {previous}")


def _wait_stream_open(page) -> None:
    page.wait_for_function(
        "/stream: (live|alive)/.test(document.querySelector('[data-testid=stream-status]').textContent)"
    )


@pytest.fixture
def chat(page, ui_server):
    open_chat(page, ui_server["base_url"])
    return page


def _count(page, cls: str) -> int:
    return page.locator(f"{LOG} .{cls}").count()


def _turn(page, text: str = "hi bob", n: int = 1) -> None:
    send(page, text)
    page.wait_for_function(f"document.querySelectorAll('{LOG} .msg-info').length >= {n}")


def _session_id(page) -> str:
    match = re.search(r"[A-Z2-7]{8}", page.inner_text("[data-testid=session-label]"))
    assert match, page.inner_text("[data-testid=session-label]")
    return match.group(0)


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


# ----------------------------------------------------------------------
# page structure
# ----------------------------------------------------------------------
def test_banner_status_line_and_prompt(chat) -> None:
    assert chat.locator("[data-testid=chat-banner]").is_visible()
    banner = chat.inner_text("[data-testid=chat-banner]")
    assert "/help" in banner
    log = chat.locator(LOG)
    assert log.get_attribute("role") == "log"
    assert "monospace" in log.evaluate("e => getComputedStyle(e).fontFamily").lower() or \
        "mono" in log.evaluate("e => getComputedStyle(e).fontFamily").lower()
    status = chat.inner_text("[data-testid=status-line]")
    assert "ready" in status and "stream: off" in status and "sessions" in status
    assert "no session" in chat.inner_text("[data-testid=session-label]")
    assert "❯" in chat.inner_text("[data-testid=prompt]")
    assert chat.get_attribute("#chat-text", "placeholder").startswith("Ask me anything")


def test_layout_fills_free_space_both_panels(chat) -> None:
    viewport = chat.viewport_size
    column = chat.locator("[data-testid=chat-column]").bounding_box()
    sidebar = chat.locator("[data-testid=sidebar]").bounding_box()
    panel = chat.locator("[data-testid=sessions-panel]").bounding_box()
    header = chat.locator("[data-testid=page-title]").bounding_box()
    assert sidebar["width"] > 150 and panel["width"] > 150
    assert abs(column["x"] - (sidebar["x"] + sidebar["width"])) <= 4
    assert abs((column["x"] + column["width"]) - panel["x"]) <= 4
    assert abs(column["width"] - (viewport["width"] - sidebar["width"] - panel["width"])) <= 4
    assert column["y"] >= header["y"] + header["height"] - 1
    assert abs(column["y"] + column["height"] - viewport["height"]) <= 4  # to the bottom

    chat.click("[data-testid=sidebar-toggle]")
    chat.click("[data-testid=sessions-collapse]")
    chat.locator("[data-testid=sessions-expand]").wait_for()
    sidebar = _stable_box(chat, "[data-testid=sidebar]")
    column = _stable_box(chat, "[data-testid=chat-column]")
    rail = _stable_box(chat, "[data-testid=sessions-panel]")
    assert sidebar["width"] <= 64 and rail["width"] <= 48
    assert abs(column["x"] - sidebar["width"]) <= 4
    assert abs(column["width"] - (viewport["width"] - sidebar["width"] - rail["width"])) <= 4
    assert chat.locator("[data-testid=session-row]").count() == 0 or not \
        chat.locator("[data-testid=session-row]").first.is_visible()
    shot(chat, "chat-panels-collapsed")
    # restore for the other tests' persisted prefs (fresh context anyway)
    chat.click("[data-testid=sessions-expand]")
    chat.click("[data-testid=sidebar-toggle]")


# ----------------------------------------------------------------------
# input (ports test_chat_input)
# ----------------------------------------------------------------------
def test_input_cleared_and_echoed(chat) -> None:
    send(chat, "hello bob")
    chat.wait_for_selector(f"{LOG} >> text=Casual greeting")
    assert chat.input_value("#chat-text") == ""
    assert chat.evaluate("document.activeElement.id") == "chat-text"
    users = chat.locator(f"{LOG} .msg-user .body").all_inner_texts()
    assert users == ["hello bob"]
    assert chat.locator("[data-testid=chat-banner]").count() == 0  # banner only on an empty log


def test_input_cleared_on_every_send(chat) -> None:
    send(chat, "first")
    chat.wait_for_selector(f"{LOG} .msg-info")
    assert chat.input_value("#chat-text") == ""
    send(chat, "second")
    assert chat.input_value("#chat-text") == ""
    chat.wait_for_function(f"document.querySelectorAll('{LOG} .msg-router').length >= 2")
    assert chat.input_value("#chat-text") == ""


def test_input_cleared_before_response(chat) -> None:
    held = _hold_chat(chat)
    send(chat, "hello bob")
    _wait_held(chat, held)
    assert chat.input_value("#chat-text") == ""  # request still pending
    held[0].continue_()
    chat.wait_for_selector(f"{LOG} >> text=Casual greeting")


def test_empty_input_is_ignored(chat) -> None:
    send(chat, "   ")
    send(chat, "/help")  # the next real send is the first block
    chat.wait_for_selector(f"{LOG} .msg-harness")
    assert block_types(chat) == ["user", "harness"]
    assert chat.inner_text(f"{LOG} .msg-user .body") == "/help"


def test_arrow_up_recalls_last_line(chat) -> None:
    _turn(chat, "first line")
    chat.press("#chat-text", "ArrowUp")
    assert chat.input_value("#chat-text") == "first line"


def test_failed_send_restores_text(chat) -> None:
    chat.route("**/api/chat", lambda route: route.fulfill(
        status=404, content_type="application/json", body='{"detail": "unknown session id"}'))
    send(chat, "keep me")
    chat.wait_for_selector(f"{LOG} .msg-error >> text=unknown session id")  # the server detail
    assert "request failed" not in chat.inner_text(LOG)
    assert chat.locator(f"{LOG} .msg-user .body").all_inner_texts() == ["keep me"]
    assert chat.input_value("#chat-text") == "keep me"


def test_network_error_restores_text(chat) -> None:
    chat.route("**/api/chat", lambda route: route.abort())
    send(chat, "keep me")
    chat.wait_for_selector(f"{LOG} >> text=request failed")
    assert chat.input_value("#chat-text") == "keep me"


def test_restore_keeps_newly_typed_text(chat) -> None:
    held = _hold_chat(chat)
    send(chat, "old")
    _wait_held(chat, held)
    chat.fill("#chat-text", "new")
    held[0].abort()
    chat.wait_for_selector(f"{LOG} >> text=request failed")
    assert chat.input_value("#chat-text") == "new"


# ----------------------------------------------------------------------
# typed blocks (ports test_message_format)
# ----------------------------------------------------------------------
def test_reply_is_split_into_typed_blocks(chat) -> None:
    _turn(chat)
    router = chat.locator(f"{LOG} .msg-router")
    response = chat.locator(f"{LOG} .msg-response")
    info = chat.locator(f"{LOG} .msg-info")
    assert router.count() == response.count() == info.count() == 1
    assert router.locator(".tag").inner_text() == "[routed to hermes]"
    assert router.locator(".body").inner_text() == "Casual greeting"
    assert response.locator(".tag").inner_text() == "[response]"
    assert response.locator(".body").inner_text() == HERMES_REPLY
    assert info.locator(".tag").inner_text() == "[info]"
    info_body = info.locator(".body").inner_text()
    assert info_body.startswith("Resume this session with:") and "Messages:" in info_body
    assert _count(chat, "msg-streaming") == 0
    status = chat.inner_text("[data-testid=status-line]")
    assert f"session {_session_id(chat)}" in status
    shot(chat, "chat")


def test_every_message_has_timestamp_and_order(chat) -> None:
    _turn(chat)
    assert [t for t in block_types(chat) if t != "streaming"] == ["user", "router", "response", "info"]
    for ts in chat.locator(f"{LOG} [data-testid=msg] .ts").all_inner_texts():
        assert TS.match(ts), ts


def test_no_duplicates_on_second_turn(chat) -> None:
    _turn(chat, "one", 1)
    _turn(chat, "two", 2)
    for cls in ("msg-user", "msg-router", "msg-response", "msg-info"):
        assert _count(chat, cls) == 2, cls


def test_types_are_distinguishable(chat) -> None:
    _turn(chat)
    color = lambda sel: chat.eval_on_selector(f"{LOG} {sel} .tag", "e => getComputedStyle(e).color")  # noqa: E731
    assert len({color(s) for s in (".msg-user", ".msg-router", ".msg-response", ".msg-info")}) == 4


def test_help_is_harness_block(chat, ui_server) -> None:
    send(chat, "/help")
    block = chat.wait_for_selector(f"{LOG} .msg-harness >> text=commands:")
    assert "/clear [id|status]" in block.inner_text()
    harness = chat.locator(f"{LOG} .msg-harness")
    assert harness.count() == 1
    assert harness.locator(".tag").inner_text() == "[harness]"
    assert ui_server["adapter"].specs == []


def test_unknown_command_is_error_block(chat, ui_server) -> None:
    send(chat, "/foo")
    chat.wait_for_selector(f"{LOG} .msg-error")
    error = chat.locator(f"{LOG} .msg-error")
    assert error.count() == 1
    assert error.locator(".tag").inner_text() == "[error]"
    assert "unknown command /foo" in error.locator(".body").inner_text()
    assert ui_server["adapter"].specs == []
    assert "no session" in chat.inner_text("[data-testid=session-label]")


def test_path_text_still_routed(chat, ui_server) -> None:
    send(chat, "/etc/hosts — what is this?")
    chat.wait_for_selector(f"{LOG} .msg-router")
    assert chat.locator(f"{LOG} .msg-harness, {LOG} .msg-error").count() == 0
    chat.wait_for_selector(f"{LOG} .msg-info")
    assert len(ui_server["adapter"].specs) == 1


@pytest.mark.parametrize(
    "ui_events",
    [[StreamEvent(kind="final", final_text="<img src=x onerror=\"window.__pwned=1\"> hi")]],
    indirect=True,
)
def test_reply_is_rendered_as_text(chat) -> None:
    send(chat, "hi")
    chat.wait_for_selector(f"{LOG} .msg-response")
    assert chat.evaluate("window.__pwned") is None
    assert "<img" in chat.inner_text(f"{LOG} .msg-response .body")
    assert _count(chat, "msg-info") == 0


@pytest.mark.parametrize("ui_events", [[StreamEvent(kind="failed", error="boom")]], indirect=True)
def test_failed_run_is_error_block(chat) -> None:
    send(chat, "hi")
    chat.wait_for_selector(f"{LOG} .msg-error")
    assert "boom" in chat.inner_text(f"{LOG} .msg-error")


@pytest.mark.parametrize("ui_events", [[StreamEvent(kind="final", final_text="  \n")]], indirect=True)
def test_empty_reply_is_visible(chat) -> None:
    send(chat, "hi")
    chat.wait_for_selector(f"{LOG} .msg-response", timeout=5000)
    assert chat.inner_text(f"{LOG} .msg-response .body") == "(empty reply)"
    assert _count(chat, "msg-info") == 0


def _turn_types(page) -> list[list[str]]:
    turns: list[list[str]] = []
    for kind in block_types(page):
        if kind == "user":
            turns.append([kind])
        elif turns and kind not in ("streaming", "tool"):
            turns[-1].append(kind)
    return turns


@pytest.mark.parametrize("ui_delay", [0], indirect=True)
@pytest.mark.parametrize(
    ("ui_events", "last"),
    [([StreamEvent(kind="failed", error="boom")], "error"), (hermes_events(), "response")],
    indirect=["ui_events"],
)
def test_route_line_follows_its_user_block(chat, last) -> None:
    send(chat, "one")
    chat.wait_for_selector(f"{LOG} .msg-router")
    _wait_stream_open(chat)  # turn 1's run may already be over
    delay_chat_answers(chat, 0.6)  # turn 2: the SSE final lands before the POST answer
    send(chat, "two")
    chat.wait_for_function(f"document.querySelectorAll('{LOG} .msg-router').length >= 2")
    chat.wait_for_selector(f"{LOG} .msg-{last}")
    turns = _turn_types(chat)
    assert len(turns) == 2
    for turn in turns:
        assert turn[:2] == ["user", "router"], turns
    assert turns[1][2] == last, turns


_FALLBACK_AFTER_ROUTE = """() => Array.from(document.querySelectorAll('#chat-log .msg-harness'))
  .filter(e => e.textContent.includes('routed by fallback rules'))
  .map(e => (e.previousElementSibling || {dataset: {}}).dataset.type)"""


@pytest.mark.parametrize("ui_outputs", [["garbage-not-json"]], indirect=True)
def test_fallback_banner_and_notice(chat) -> None:
    _turn(chat, "hi bob", 1)
    banner = chat.locator("[data-testid=fallback-banner]")
    assert banner.is_visible()
    assert chat.evaluate(_FALLBACK_AFTER_ROUTE) == ["router"]
    _turn(chat, "again", 2)
    assert chat.evaluate(_FALLBACK_AFTER_ROUTE) == ["router", "router"]
    shot(chat, "chat-fallback")
    chat.click("[data-testid=fallback-reset]")
    assert not banner.is_visible()


@pytest.mark.parametrize(
    "ui_events",
    [[
        StreamEvent(kind="system", text="[status] pipeline coding run 1 started"),
        StreamEvent(kind="chunk", text="working"),
        StreamEvent(kind="system", text="[status] phase plan finished in 5s"),
        StreamEvent(kind="final", final_text="all done"),
    ]],
    indirect=True,
)
def test_pipeline_status_lines_live_and_on_replay(chat, ui_server) -> None:
    send(chat, "hi bob")
    chat.wait_for_selector(f"{LOG} .msg-response")
    status = chat.locator(f"{LOG} [data-type=status]", has_text="phase plan finished")
    assert status.count() == 1
    assert status.locator(".tag").inner_text() == "[status]"
    assert status.locator(".body").inner_text() == "phase plan finished in 5s"
    assert chat.inner_text(f"{LOG} .msg-response .body") == "all done"
    sid = _session_id(chat)
    open_chat(chat, ui_server["base_url"])  # reload: a fresh, unpinned page
    send(chat, f"/session {sid}")
    chat.wait_for_function(f"document.querySelectorAll('{LOG} [data-type=status]').length >= 2")
    assert chat.locator(f"{LOG} [data-type=status] .tag").all_inner_texts().count("[status]") == 2


@pytest.mark.parametrize("ui_delay", [0.5], indirect=True)
def test_new_mid_run_retires_streaming_block(chat) -> None:
    send(chat, "hi bob")
    chat.wait_for_selector(f"{LOG} .msg-streaming")
    send(chat, "/new")
    chat.wait_for_selector(f"{LOG} .msg-harness >> text=new conversation")
    assert _count(chat, "msg-streaming") == 0
    retired = chat.locator(f"{LOG} .msg-harness >> text=stream interrupted")
    assert retired.count() == 1
    assert "reply not received; see /session history" in retired.inner_text()
    assert "no session" in chat.inner_text("[data-testid=session-label]")
    assert "stream: off" in chat.inner_text("[data-testid=status-line]")


def test_copy_last_response(chat) -> None:
    chat.context.grant_permissions(["clipboard-read", "clipboard-write"])
    _turn(chat)
    chat.click("[data-testid=copy-last-response]")
    assert chat.evaluate("navigator.clipboard.readText()") == HERMES_REPLY


# ----------------------------------------------------------------------
# fix-blocked-sessions: queue while running, Stop
# ----------------------------------------------------------------------
BANNER = "[data-testid=run-banner]"


def _wait_running(page) -> None:
    page.wait_for_selector(BANNER)
    page.wait_for_function(
        "/last: \\[status\\] gated run/.test(document.querySelector('[data-testid=run-banner]').textContent)"
    )


@pytest.mark.browser
def test_queue_message_while_running(chat, ui_server, gated_runs) -> None:
    send(chat, "build the thing")
    _wait_running(chat)
    assert "agent running: hermes" in chat.inner_text(BANNER)
    assert chat.get_attribute("#chat-text", "readonly") is None  # prompt stays usable
    send(chat, "also add tests")
    notice = chat.locator(f"{LOG} .msg-harness", has_text="queued (1)")
    notice.wait_for()
    assert notice.locator(".body").inner_text() == "queued (1) — runs when the current agent run finishes"
    assert _count(chat, "msg-error") == 0
    assert not chat.locator("[data-testid=fallback-banner]").is_visible()
    assert len(ui_server["adapter"].specs) == 1
    assert chat.locator(BANNER).is_visible()
    fbs_shot(chat, "fbs-2-queued")
    gated_runs.release()
    chat.wait_for_function(f"document.querySelectorAll('{LOG} .msg-response').length >= 2")
    assert chat.locator(f"{LOG} .msg-response .body").all_inner_texts() == ["answer 1", "answer 2"]
    specs = ui_server["adapter"].specs
    assert len(specs) == 2
    assert "also add tests" in specs[1].prompt
    chat.wait_for_selector(BANNER, state="detached")
    chat.wait_for_function("/● ready/.test(document.querySelector('[data-testid=status-line]').textContent)")
    fbs_shot(chat, "fbs-2-queued-done")


@pytest.mark.browser
def test_stop_running_session(chat, ui_server, gated_runs) -> None:
    send(chat, "build the thing")
    _wait_running(chat)
    chat.click("[data-testid=run-stop]")
    dialog = chat.locator("[role=alertdialog]")
    dialog.wait_for()
    assert "Stop the running agent?" in dialog.inner_text()
    chat.click("[data-testid=stop-confirm]")
    stopped = chat.locator(f"{LOG} .msg-stopped")
    stopped.wait_for()
    assert stopped.locator(".tag").inner_text() == "[stopped]"
    assert stopped.locator(".body").inner_text() == "stopped by user"
    assert _count(chat, "msg-error") == 0  # a user stop is not an error
    chat.wait_for_selector(BANNER, state="detached")
    chat.wait_for_function("/● ready/.test(document.querySelector('[data-testid=status-line]').textContent)")
    assert chat.locator(f"{LOG} .msg-harness", has_text="stopped the running agent in session").count() == 1
    assert gated_runs.finished == [(1, "cancelled")]  # the run was reaped, not left running
    assert _count(chat, "msg-response") == 0
    fbs_shot(chat, "fbs-3-stopped")
