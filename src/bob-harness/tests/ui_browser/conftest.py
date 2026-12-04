"""Browser (Playwright) fixtures for the React web dashboard (task 28).

A real uvicorn server runs the gateway app in a background thread with the
same R-3 seams as tests/test_gateway_app.py (fake router model + a scripted
adapter + a fake scheduler) — zero network, zero secrets. The gateway serves
the REAL Vite build (``spa_dir=None``): run ``scripts/web.sh build`` first; a
missing bundle FAILS the suite (never a silent skip). The scripted hermes run
replays the recorded live stdout (tests/fixtures/hermes-resume-probe.out
shape) so the browser sees the real chunk/final/footer structure.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

try:  # module-level importorskip in a conftest can error instead of skip
    from playwright import sync_api
except ImportError:  # pragma: no cover - dev dependency missing
    sync_api = None
import uvicorn

from bob_harness.adapters.base import StreamEvent
from bob_harness.gateway.spa import SPA_DIR
from bob_harness.session_manager import SessionManager
from tests.conftest import UI_PASSWORD, UI_USER
from tests.test_gateway_app import API_KEY, _FakeScheduler, make_app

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


@pytest.fixture(scope="session", autouse=True)
def _require_web_build() -> None:
    """The e2e suite drives the REAL bundle: fail (not skip) when missing."""
    if not (SPA_DIR / "index.html").is_file():
        pytest.fail(f"{SPA_DIR / 'index.html'} missing — run scripts/web.sh build first")


def seeded_scheduler() -> _FakeScheduler:
    """Two cron jobs (spawn_agent, run_script) + an interval job (list +
    detail) for the Home/Jobs pages."""
    fake = _FakeScheduler()
    fake.jobs = [
        {"id": "daily-report", "kind": "spawn_agent", "created_ts": "2026-11-13T00:00:00+00:00",
         "schedule": {"type": "cron"}},
        {"id": "AAAAAAAA", "kind": "drop_task", "created_ts": "2026-11-14T00:00:00+00:00",
         "schedule": {"type": "interval"}},
        {"id": "BBBBBBBB", "kind": "run_script", "created_ts": "2026-11-15T00:00:00+00:00",
         "schedule": {"type": "cron"}},
    ]
    next_run = (datetime.now(timezone.utc) + timedelta(hours=3)).isoformat()
    fake.details = {
        "daily-report": {
            "id": "daily-report",
            "kind": "spawn_agent",
            "created_ts": "2026-11-13T00:00:00+00:00",
            "schedule": {"type": "cron", "expr": "0 0 9 * * *"},
            "next_run": next_run,
            "payload": {"agent": "hermes", "prompt": "write the daily report"},
            "runs": [
                {"ts": "2026-12-01T09:00:00+00:00", "outcome": "fired"},
                {"ts": "2026-12-02T09:00:00+00:00", "outcome": "error"},
            ],
        },
        "AAAAAAAA": {
            "id": "AAAAAAAA",
            "kind": "drop_task",
            "created_ts": "2026-11-14T00:00:00+00:00",
            "schedule": {"type": "interval", "seconds": 3600},
            "next_run": None,
            "payload": {"description": "hourly tick"},
            "runs": [],
        },
        # The engine projection of argv ["/opt/data/scripts/backup.sh",
        # "--token", "s3cr3t"]: basename + argument COUNT only.
        "BBBBBBBB": {
            "id": "BBBBBBBB",
            "kind": "run_script",
            "created_ts": "2026-11-15T00:00:00+00:00",
            "schedule": {"type": "cron", "expr": "0 30 2 * * *"},
            "next_run": None,
            "payload": {"script": "backup.sh", "args": 2, "timeout_s": 600},
            "runs": [],
        },
    }
    return fake


# (title, age) newest first: the sessions panel sorts by ``updated`` desc.
SEEDED_SESSIONS = [("Seeded alpha", timedelta(minutes=10)), ("Seeded beta", timedelta(hours=5)),
                   ("Seeded gamma", timedelta(days=2))]


def seed_sessions(cfg) -> list[str]:
    """Three idle web sessions with a one-turn transcript each (user, router,
    agent_final with a hermes-style footer), written straight to disk by a
    second manager (like the terminal CLI would); ``updated`` is back-dated
    per :data:`SEEDED_SESSIONS`. Returns the ids in that (newest-first) order."""

    async def _build() -> list[str]:
        manager = SessionManager(cfg)
        ids = []
        for title, _age in SEEDED_SESSIONS:
            session = await manager.get_or_create(title=title)
            await session.append_event("user", {"text": f"question for {title}", "source": "web"})
            await manager.move(session, "routing")
            await session.append_event("router", {"agent": "hermes", "task_title": title})
            await manager.move(session, "agent_running")
            await session.append_event(
                "agent_final",
                {"text": f"answer for {title}", "meta": {"response": f"answer for {title}",
                                                          "info": "Messages:       2"}},
            )
            for state in ("relaying", "idle"):
                await manager.move(session, state)
            ids.append(session.id)
        return ids

    # sync Playwright owns this thread's event loop: build on a worker thread
    with ThreadPoolExecutor(max_workers=1) as pool:
        ids = pool.submit(asyncio.run, _build()).result()
    root = SessionManager(cfg).sessions_root
    now = datetime.now(timezone.utc)
    for sid, (_title, age) in zip(ids, SEEDED_SESSIONS):
        meta_path = root / sid / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["updated"] = (now - age).strftime("%Y-%m-%dT%H:%M:%SZ")
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
    return ids


@pytest.fixture
def seeded_sessions(cfg) -> list[str]:
    """Opt-in: the 3 seeded sessions (newest first)."""
    return seed_sessions(cfg)


# (id, state, description, origin) — TaskStore layout: tasks/<id>/{task.yaml,state.json}
SEEDED_TASKS = [
    ("TASKDONE", "DONE", "Summarise the weekly sales report", "user"),
    ("TASKWAIT", "WAITING_INPUT", "Book a table for the team dinner", "user"),
    ("TASKFAIL", "FAILED", "Scrape the pricing page of the competitor", "schedule"),
]


def seed_tasks(cfg) -> list[str]:
    """Three picked-up tasks (DONE / WAITING_INPUT / FAILED) written straight
    to ``<data_dir>/tasks/<id>/`` (task.yaml + born-style state.json, a short
    events.jsonl, result.md for the DONE one). Returns the ids."""
    root = Path(cfg.storage.data_dir) / "tasks"
    now = datetime.now(timezone.utc)
    for index, (task_id, state, description, origin) in enumerate(SEEDED_TASKS):
        directory = root / task_id
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "task.yaml").write_text(
            f"description: {description}\norigin: {origin}\n", encoding="utf-8"
        )
        updated = (now - timedelta(minutes=5 * (index + 1))).strftime("%Y-%m-%dT%H:%M:%SZ")
        (directory / "state.json").write_text(json.dumps({
            "id": task_id, "state": state, "attempt": 0, "agent_session": None,
            "parent": None, "origin": origin, "depth": 0, "updated": updated,
        }), encoding="utf-8")
        events = [{"task_id": task_id, "kind": "transition", "ts": updated,
                   "data": {"old": "appeared", "new": "RUNNING"}}]
        if state == "WAITING_INPUT":
            events.append({"task_id": task_id, "kind": "gate_opened", "ts": updated,
                           "data": {"question": "secret question text"}})
        (directory / "events.jsonl").write_text(
            "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
        )
        if state == "DONE":
            (directory / "result.md").write_text("# Weekly sales\n\nAll good.\n", encoding="utf-8")
    return [row[0] for row in SEEDED_TASKS]


@pytest.fixture
def seeded_tasks(cfg) -> list[str]:
    """Opt-in: the 3 seeded tasks (DONE / WAITING_INPUT / FAILED)."""
    return seed_tasks(cfg)


SEEDED_SKILLS = [
    ("web-search", "Web search", "Search the web with the configured provider and cite the sources."),
    ("pdf-extract", "PDF extract", "Extract tables and text from PDF files into Markdown."),
    ("s3-upload", "S3 upload", "Upload result files to an AWS S3 bucket with a presigned link."),
]


def seed_skills(cfg) -> list[str]:
    """Three skills under ``<data_dir>/skills/<slug>/SKILL.md`` (frontmatter
    name + description). Returns the slugs."""
    root = Path(cfg.storage.data_dir) / "skills"
    for slug, name, description in SEEDED_SKILLS:
        folder = root / slug
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n\nSteps.\n",
            encoding="utf-8",
        )
    return [row[0] for row in SEEDED_SKILLS]


@pytest.fixture
def seeded_skills(cfg) -> list[str]:
    """Opt-in: the 3 seeded skills."""
    return seed_skills(cfg)


class FakeTaskLoop:
    """The ``taskloop_.answer`` seam: records the answer and flips the task's
    state.json from WAITING_INPUT to RUNNING (the real resume transition)."""

    def __init__(self, cfg) -> None:
        self.root = Path(cfg.storage.data_dir) / "tasks"
        self.answers: list[tuple[str, str]] = []

    async def answer(self, task_id: str, text: str) -> None:
        self.answers.append((task_id, text))
        path = self.root / task_id / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        state["state"] = "RUNNING"
        path.write_text(json.dumps(state), encoding="utf-8")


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
    taskloop = FakeTaskLoop(cfg)
    app, adapter, bus, manager = make_app(
        cfg,
        outputs=ui_outputs,
        events=ui_events,
        # The SSE stream opens only after the POST response and the bus does
        # not replay: the first event must come well after the subscribe
        # (default 0.25 s; ui_delay overrides it for race tests).
        delay_s=ui_delay,
        scheduler_=seeded_scheduler(),
        taskloop_=taskloop,
        spa_dir=None,  # the REAL build (scripts/web.sh build)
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
        yield {"base_url": f"http://127.0.0.1:{port}", "adapter": adapter, "manager": manager, "bus": bus,
               "taskloop": taskloop}
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive(), "uvicorn did not stop"


class GatedRuns:
    """Replaces the scripted adapter's ``run`` (fix-blocked-sessions e2e):
    run ``n`` yields a ``[status]`` line and a chunk, then — when ``n`` is in
    ``hold`` — waits on a ``threading.Event`` (the server loop runs in another
    thread) before its final ``answer <n>``. ``finished`` records each run's
    ``finally`` (``"done"`` or ``"cancelled"``): a stop must reap the run."""

    def __init__(self, adapter, hold: set[int], bus=None, manager=None) -> None:
        self.adapter = adapter
        self.hold = hold
        self.bus = bus
        self.manager = manager
        self.gate = threading.Event()
        self.finished: list[tuple[int, str]] = []
        adapter.run = self._run

    def release(self) -> None:
        self.gate.set()

    async def _wait_for_stream(self, timeout_s: float = 10.0) -> None:
        """The SSE stream subscribes after the POST answer and the bus does
        not replay: wait (bounded) until a ``sse:<sid>:…`` sink exists for a
        session with a live run before yielding the first event."""
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            sids = {name.split(":")[1] for name in self.bus.sink_names if name.startswith("sse:")}
            if any(self.manager.runs.active(sid) for sid in sids):
                return
            await asyncio.sleep(0.02)
        raise AssertionError("no SSE subscriber for the running session")

    async def _run(self, spec):
        self.adapter.specs.append(spec)
        n = len(self.adapter.specs)
        outcome = "cancelled"
        try:
            await self._wait_for_stream()
            yield StreamEvent(kind="system", text=f"[status] gated run {n} started")
            yield StreamEvent(kind="chunk", text=f"working on run {n}")
            while n in self.hold and not self.gate.is_set():
                await asyncio.sleep(0.05)
            yield StreamEvent(kind="final", final_text=f"answer {n}")
            outcome = "done"
        finally:
            self.finished.append((n, outcome))


@pytest.fixture
def gated_runs(ui_server) -> Iterator[GatedRuns]:
    """Run 1 stays live until ``gated_runs.release()``; later runs finish."""
    gated = GatedRuns(ui_server["adapter"], hold={1}, bus=ui_server["bus"],
                      manager=ui_server["manager"])
    yield gated
    gated.release()  # never leave a run hanging at teardown


def fbs_shot(page, name: str) -> None:
    """Save ``$BOB_UI_SHOTS/<name>.png`` (fix-blocked-sessions screenshots)
    when BOB_UI_SHOTS is set (no-op otherwise)."""
    target = os.environ.get("BOB_UI_SHOTS")
    if target:
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / f"{name}.png"), full_page=True)


def login_through_form(pg, base_url: str) -> None:
    """Sign in via the real login form (no dialogs, no API key)."""
    pg.goto(base_url + "/")
    pg.wait_for_url("**/login")
    pg.fill("#username", UI_USER)
    pg.fill("#password", UI_PASSWORD)
    pg.click("#login-submit")
    pg.wait_for_selector("[data-testid=home-page]")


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
    """Save ``$BOB_UI_SHOTS/28-<name>-<theme>.png`` (theme = the applied
    ``html[data-theme]``) when BOB_UI_SHOTS is set (no-op otherwise)."""
    target = os.environ.get("BOB_UI_SHOTS")
    if target:
        theme = page.evaluate("document.documentElement.dataset.theme") or "light"
        Path(target).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(target) / f"28-{name}-{theme}.png"), full_page=True)


def settle_animations(page, selector: str) -> None:
    """Wait until every CSS animation on ``selector`` (e.g. a sheet's
    slide-in) has finished — a condition, never a fixed sleep."""
    page.wait_for_function(
        "sel => { const el = document.querySelector(sel);"
        " return !!el && el.getAnimations({subtree: true}).every(a => a.playState === 'finished'); }",
        arg=selector,
    )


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


def open_chat(page, base_url: str) -> None:
    """Navigate to the chat page and wait for the prompt."""
    page.goto(base_url + "/chat")
    page.wait_for_selector("#chat-text")


def send(page, text: str) -> None:
    """Type into the ``❯`` prompt and press Enter."""
    page.fill("#chat-text", text)
    page.press("#chat-text", "Enter")


def block_types(page) -> list[str]:
    """The chat log block types in DOM order (``data-type`` of each
    ``[data-testid=msg]``)."""
    return page.eval_on_selector_all(
        "#chat-log [data-testid=msg]",
        "els => els.map(e => e.dataset.type)",
    )
