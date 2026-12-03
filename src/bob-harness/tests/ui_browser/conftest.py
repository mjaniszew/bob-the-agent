"""Browser (Playwright) fixtures for the gateway page.

A real uvicorn server runs the gateway app in a background thread with the
same R-3 seams as tests/test_gateway_app.py (fake router model + a scripted
adapter) — zero network, zero secrets. The scripted hermes run replays the
recorded live stdout (tests/fixtures/hermes-resume-probe.out shape) so the
browser sees the real chunk/final/footer structure.
"""
from __future__ import annotations

import os
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

try:  # module-level importorskip in a conftest can error instead of skip
    from playwright import sync_api
except ImportError:  # pragma: no cover - dev dependency missing
    sync_api = None
import uvicorn

from bob_harness.adapters.base import StreamEvent
from tests.conftest import UI_PASSWORD, UI_USER
from tests.test_gateway_app import API_KEY, make_app

CHROMIUM = os.environ.get("BOB_UI_CHROMIUM", "/usr/bin/chromium")
HERMES_REPLY = "Yo! 👋 What can I help you with — web search, browsing, document tasks, quick summaries? Just say the word."
HERMES_FOOTER = [
    "Resume this session with:",
    "  hermes --resume 20261130_152549_924281 -p simple",
    '  hermes -c "Friendly greeting" -p simple',
    "Session:        20261130_152549_924281",
    "Title:          Friendly greeting",
    "Duration:       4s",
    "Messages:       2 (1 user, 0 tool calls)",
]
HERMES_SESSION_REF = "20261130_152549_924281"


def hermes_events() -> list[StreamEvent]:
    """The adapter's real output shape for the task-file example turn:
    one chunk per relayed line, then ONE final joining them all."""
    lines = [HERMES_REPLY, *HERMES_FOOTER]
    return [
        *[StreamEvent(kind="chunk", text=line) for line in lines],
        StreamEvent(kind="final", final_text="\n".join(lines), session_ref=HERMES_SESSION_REF),
    ]


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def ui_events(request) -> list[StreamEvent]:
    """Adapter script; override per test with
    @pytest.mark.parametrize("ui_events", [[...]], indirect=True)."""
    return getattr(request, "param", None) or hermes_events()


@pytest.fixture
def ui_delay(request) -> float:
    """Adapter per-event delay; override per test with
    @pytest.mark.parametrize("ui_delay", [0], indirect=True) (race tests)."""
    param = getattr(request, "param", None)
    return 0.25 if param is None else param


@pytest.fixture
def ui_outputs(request) -> list:
    """Fake router model outputs (it repeats its last one); override per test
    with @pytest.mark.parametrize("ui_outputs", [[...]], indirect=True) —
    e.g. ["garbage-not-json"] makes every schema call fail -> keyword fallback."""
    return getattr(request, "param", None) or [{"agent": "hermes", "task_title": "Casual greeting"}]


@pytest.fixture
def ui_server(cfg, ui_events, ui_delay, ui_outputs) -> Iterator[dict]:
    """Start the gateway on a free loopback port; yields base_url + seams."""
    if sync_api is None:
        pytest.skip("playwright not installed")
    if not Path(CHROMIUM).exists() and shutil.which("chromium") is None:
        pytest.skip(f"no chromium at {CHROMIUM}")
    app, adapter, bus, manager = make_app(
        cfg,
        outputs=ui_outputs,
        events=ui_events,
        # The SSE stream opens only after the POST response and the bus does
        # not replay: the first event must come well after the subscribe
        # (default 0.25 s; ui_delay overrides it for race tests).
        delay_s=ui_delay,
    )
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", timeout_graceful_shutdown=2))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("uvicorn thread exited during startup")
        if time.monotonic() > deadline:
            raise RuntimeError("uvicorn did not start")
        time.sleep(0.05)
    try:
        yield {"base_url": f"http://127.0.0.1:{port}", "adapter": adapter, "manager": manager, "bus": bus}
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "uvicorn did not stop"


def login_through_form(pg, base_url: str) -> None:
    """Sign in via the real login form (no dialogs, no API key)."""
    pg.goto(base_url + "/")
    pg.wait_for_url("**/login")
    pg.fill("input[name=username]", UI_USER)
    pg.fill("input[type=password]", UI_PASSWORD)
    pg.click("#login-submit")
    pg.wait_for_selector("#chat-form")


@pytest.fixture
def raw_page(ui_server):
    """Fresh, NOT logged-in page; ``raw_page.dialogs`` records any dialog (must stay empty)."""
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        pg = context.new_page()
        pg.dialogs = []
        pg.on("dialog", lambda dialog: (pg.dialogs.append(dialog.message), dialog.dismiss()))
        yield pg
        context.close()
        browser.close()


@pytest.fixture
def page(ui_server):
    """Logged-in page: signs in through the login form with the test credentials."""
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        pg = context.new_page()
        login_through_form(pg, ui_server["base_url"])
        yield pg
        context.close()
        browser.close()


@pytest.fixture
def themed_page(ui_server):
    """Factory for theme tests (task 27): ``themed_page(color_scheme="light",
    theme_cookie=None, login=True)`` opens a page in a FRESH context with the
    emulated OS colour scheme, optionally a pre-set ``bob_harness_theme``
    cookie, signed in through the form unless ``login=False``. All contexts
    share one browser and close at teardown."""
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        contexts = []

        def make(color_scheme: str = "light", theme_cookie: str | None = None, login: bool = True):
            context = browser.new_context(viewport={"width": 1280, "height": 900}, color_scheme=color_scheme)
            contexts.append(context)
            if theme_cookie is not None:
                context.add_cookies([{"name": "bob_harness_theme", "value": theme_cookie,
                                      "url": ui_server["base_url"]}])
            pg = context.new_page()
            if login:
                login_through_form(pg, ui_server["base_url"])
            return pg

        yield make
        for context in contexts:
            context.close()
        browser.close()


def shot(page, name: str) -> None:
    """Save a proof screenshot when BOB_UI_SHOTS is set (no-op otherwise)."""
    target = os.environ.get("BOB_UI_SHOTS")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / f"{name}.png"), full_page=True)


def delay_chat_answers(page, seconds: float) -> None:
    """Hold every ``POST /api/chat`` answer for ``seconds`` in the browser:
    the run's SSE events then deterministically arrive BEFORE the route-line
    answer (the server already spawned the run)."""

    def _handler(route) -> None:
        if route.request.method != "POST":
            route.continue_()
            return
        response = route.fetch()
        time.sleep(seconds)
        route.fulfill(response=response)

    page.route("**/api/chat", _handler)


def block_types(page) -> list[str]:
    """The chatlog block types in DOM order (``msg-user`` -> ``user`` ...)."""
    return page.eval_on_selector_all(
        "#chatlog .msg",
        "els => els.map(e => (e.className.match(/msg-(\\w+)/) || [])[1])",
    )
