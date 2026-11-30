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
import uvicorn  # noqa: E402

from bob_harness.adapters.base import StreamEvent  # noqa: E402
from tests.test_gateway_app import API_KEY, make_app  # noqa: E402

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
def ui_server(cfg, ui_events) -> Iterator[dict]:
    """Start the gateway on a free loopback port; yields base_url + seams."""
    if sync_api is None:
        pytest.skip("playwright not installed")
    if not Path(CHROMIUM).exists() and shutil.which("chromium") is None:
        pytest.skip(f"no chromium at {CHROMIUM}")
    app, adapter, bus, manager = make_app(
        cfg,
        outputs=[{"agent": "hermes", "task_title": "Casual greeting"}],  # fake router repeats its last output
        events=ui_events,
        # The SSE stream opens only after the POST response and the bus does
        # not replay: the first event must come well after the subscribe.
        delay_s=0.25,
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


@pytest.fixture
def page(ui_server):
    """Logged-in page: the login window.prompt is answered with the test key."""
    with sync_api.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        pg = context.new_page()
        pg.on("dialog", lambda dialog: dialog.accept(API_KEY))
        pg.goto(ui_server["base_url"] + "/")
        pg.wait_for_selector("text=signed in: cookie issued")
        yield pg
        context.close()
        browser.close()


def shot(page, name: str) -> None:
    """Save a proof screenshot when BOB_UI_SHOTS is set (no-op otherwise)."""
    target = os.environ.get("BOB_UI_SHOTS")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / f"{name}.png"), full_page=True)
