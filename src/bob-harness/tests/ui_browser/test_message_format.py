"""Browser tests: typed, timestamped, color-coded chat blocks (UI improvement 3).

Every chat message is one ``.msg.msg-<type>`` block with a ``.ts`` / ``.tag``
/ ``.body``; an agent reply is split into ``[response]`` + ``[info]`` (the
server's ``meta.response`` / ``meta.info``), the route line is rendered once
and harness command results are ``[harness]`` / ``[error]`` blocks.
"""

import re

import pytest

from bob_harness.adapters.base import StreamEvent
from tests.ui_browser.conftest import block_types, delay_chat_answers, hermes_events, shot

pytestmark = pytest.mark.browser
TS = re.compile(r"^\d\d:\d\d:\d\d$")


def _send(page, text: str) -> None:
    page.fill("#chat-text", text)
    page.click("#chat-form button[type=submit]")


def _turn(page, text: str = "hi bob", n: int = 1) -> None:
    _send(page, text)
    page.wait_for_function(f"document.querySelectorAll('#chatlog .msg-info').length >= {n}")


def _reload(page) -> None:
    # cookie + sessionStorage persist: no login prompt, no "signed in" block.
    page.reload()
    page.wait_for_selector("#chat-form")


def test_reply_is_split_into_typed_blocks(page) -> None:
    _turn(page)
    router = page.locator("#chatlog .msg-router")
    response = page.locator("#chatlog .msg-response")
    info = page.locator("#chatlog .msg-info")
    assert router.count() == response.count() == info.count() == 1
    assert router.inner_text().endswith("[routed to hermes] Casual greeting")
    assert response.locator(".tag").inner_text() == "[response]"
    assert response.locator(".body").inner_text().startswith("Yo!")
    assert "Resume this session" not in response.inner_text()
    assert info.locator(".tag").inner_text() == "[info]"
    info_body = info.locator(".body").inner_text()
    assert info_body.startswith("Resume this session with:") and "Messages:" in info_body
    assert page.locator("#chatlog .msg-streaming").count() == 0
    shot(page, "ui3-after-formatted")


def test_every_message_has_timestamp_and_order(page) -> None:
    _turn(page)
    blocks = page.locator("#chatlog .msg")
    types = [blocks.nth(i).get_attribute("class") for i in range(blocks.count())]
    order = [next(t for t in ("msg-user", "msg-router", "msg-response", "msg-info") if t in c) for c in types if any(
        t in c for t in ("msg-user", "msg-router", "msg-response", "msg-info"))]
    assert order == ["msg-user", "msg-router", "msg-response", "msg-info"]
    for i in range(blocks.count()):
        assert TS.match(blocks.nth(i).locator(".ts").inner_text())


def test_no_duplicates_on_second_turn(page) -> None:
    _turn(page, "one", 1)
    _turn(page, "two", 2)
    for cls, expected in (("msg-user", 2), ("msg-router", 2), ("msg-response", 2), ("msg-info", 2)):
        assert page.locator(f"#chatlog .{cls}").count() == expected, cls
    shot(page, "ui3-after-two-turns")


def test_types_are_color_coded(page) -> None:
    _turn(page)
    color = lambda sel: page.eval_on_selector(f"#chatlog {sel} .tag", "e => getComputedStyle(e).color")
    colors = {color(s) for s in (".msg-user", ".msg-router", ".msg-response", ".msg-info")}
    assert len(colors) == 4


def test_sessions_command_is_harness_block(page) -> None:
    _turn(page)
    _reload(page)
    _send(page, "/sessions")
    page.wait_for_selector("#chatlog .msg-harness")
    harness = page.locator("#chatlog .msg-harness")
    assert harness.count() == 1
    assert harness.locator(".tag").inner_text() == "[harness]"
    assert TS.match(harness.locator(".ts").inner_text())
    assert "Casual greeting" in harness.locator(".body").inner_text()
    assert page.locator("#chatlog .command-result").count() == 0  # fragment not auto-appended
    shot(page, "ui3-after-sessions")


def test_unknown_command_is_error_block(page) -> None:
    _send(page, "/foo")
    page.wait_for_selector("#chatlog .msg-error")
    error = page.locator("#chatlog .msg-error")
    assert error.count() == 1
    assert error.locator(".tag").inner_text() == "[error]"
    assert "unknown command /foo" in error.locator(".body").inner_text()


def test_replayed_session_uses_same_format(page) -> None:
    _turn(page)
    sid = re.search(r"[A-Z2-7]{8}", page.text_content("#session-label")).group(0)
    _reload(page)
    _send(page, f"/session {sid}")
    page.wait_for_selector("#chatlog .msg-info")
    harness = page.locator("#chatlog .msg-harness")
    assert harness.count() == 1
    assert harness.locator(".body").inner_text().startswith(f"resumed session {sid}")
    # the switch clears the log: only the ONE replayed user message remains
    users = page.locator("#chatlog .msg-user .body").all_inner_texts()
    assert users == ["hi bob"]
    for cls in ("msg-router", "msg-response", "msg-info"):
        assert page.locator(f"#chatlog .{cls}").count() == 1, cls
    assert "Resume this session" not in page.inner_text("#chatlog .msg-response")
    blocks = page.locator("#chatlog .msg")
    for i in range(blocks.count()):
        assert TS.match(blocks.nth(i).locator(".ts").inner_text())
    shot(page, "ui3-after-session-replay")


@pytest.mark.parametrize(
    "ui_events",
    [[StreamEvent(kind="final", final_text="<img src=x onerror=\"window.__pwned=1\"> hi")]],
    indirect=True,
)
def test_reply_is_rendered_as_text(page) -> None:
    _send(page, "hi")
    page.wait_for_selector("#chatlog .msg-response")
    assert page.evaluate("window.__pwned") is None
    assert "<img" in page.inner_text("#chatlog .msg-response .body")
    assert page.locator("#chatlog .msg-info").count() == 0  # no footer -> no info block


@pytest.mark.parametrize("ui_events", [[StreamEvent(kind="failed", error="boom")]], indirect=True)
def test_failed_run_is_error_block(page) -> None:
    _send(page, "hi")
    page.wait_for_selector("#chatlog .msg-error")
    assert "boom" in page.inner_text("#chatlog .msg-error")


@pytest.mark.parametrize("ui_events", [[StreamEvent(kind="final", final_text="  \n")]], indirect=True)
def test_empty_reply_is_visible(page) -> None:
    _send(page, "hi")
    page.wait_for_selector("#chatlog .msg-response", timeout=5000)
    assert page.inner_text("#chatlog .msg-response .body") == "(empty reply)"
    assert page.locator("#chatlog .msg-info").count() == 0


def _turn_types(page) -> list[list[str]]:
    """Block types per turn (a turn starts at each [you] block), sign-in
    notice and streaming blocks dropped."""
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
    [
        ([StreamEvent(kind="failed", error="boom")], "error"),
        (hermes_events(), "response"),
    ],
    indirect=["ui_events"],
)
def test_route_line_follows_its_user_block(page, last) -> None:
    # A run without delay may finish before the POST answer (the route-line
    # source) arrives: the route line still goes right after its [you] block.
    _send(page, "one")
    page.wait_for_selector("#chatlog .msg-router")
    page.wait_for_timeout(500)  # let the EventSource connect (turn 1's run is already over)
    delay_chat_answers(page, 0.6)  # turn 2: the SSE final lands before the POST answer
    _send(page, "two")
    page.wait_for_function("document.querySelectorAll('#chatlog .msg-router').length >= 2")
    page.wait_for_selector(f"#chatlog .msg-{last}")
    turns = _turn_types(page)
    assert len(turns) == 2
    for turn in turns:
        assert turn[:2] == ["user", "router"], turns
    assert turns[1][2] == last, turns
    if turns[0][2:]:
        assert turns[0][2] == last, turns


_FALLBACK_AFTER_ROUTE = """() => Array.from(document.querySelectorAll('#chatlog .msg-harness'))
  .filter(e => e.textContent.includes('routed by fallback rules'))
  .map(e => (e.previousElementSibling || {className: ''}).className)"""


@pytest.mark.parametrize("ui_outputs", [["garbage-not-json"]], indirect=True)
def test_fallback_notice_from_post_answer(page) -> None:
    # The router falls back on turn 1, before any SSE stream is open: the
    # notice comes from the POST answer, right after the route line, once.
    _turn(page, "hi bob", 1)
    assert page.locator("#fallback-banner").is_visible()
    assert page.evaluate(_FALLBACK_AFTER_ROUTE) == ["msg msg-router"]
    _turn(page, "again", 2)
    assert page.evaluate(_FALLBACK_AFTER_ROUTE) == ["msg msg-router", "msg msg-router"]
    shot(page, "ui3-after-fallback")


@pytest.mark.parametrize(
    "ui_events",
    [
        [
            StreamEvent(kind="system", text="[status] pipeline coding run 1 started"),
            StreamEvent(kind="chunk", text="working"),
            StreamEvent(kind="system", text="[status] phase plan finished in 5s"),
            StreamEvent(kind="final", final_text="all done"),
        ]
    ],
    indirect=True,
)
def test_pipeline_status_lines_render_live_and_on_replay(page) -> None:
    """test-long-running-tasks: [status] chunks are visible blocks, live and
    after a /session history replay; the final still renders as [response]."""
    _send(page, "hi bob")
    page.wait_for_function("document.querySelectorAll('#chatlog .msg-response').length >= 1")
    status = page.locator("#chatlog .msg-harness", has_text="phase plan finished")
    assert status.count() == 1
    assert status.locator(".tag").inner_text() == "[status]"
    assert status.locator(".body").inner_text() == "phase plan finished in 5s"
    assert page.locator("#chatlog .msg-response .body").inner_text() == "all done"
    shot(page, "pipeline-status-live")
    sid = page.input_value("input[name=session_id]")
    _reload(page)
    _send(page, f"/session {sid}")
    page.wait_for_function(
        "Array.from(document.querySelectorAll('#chatlog .msg-harness .tag'))"
        ".filter(t => t.textContent === '[status]').length >= 2"
    )
    tags = [t for t in page.locator("#chatlog .msg-harness .tag").all_inner_texts()]
    assert tags.count("[status]") == 2
