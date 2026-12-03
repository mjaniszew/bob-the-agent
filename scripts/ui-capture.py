"""Live gateway web-UI screenshot scenarios for the React dashboard (task 28).

Playwright + Chromium against a running gateway. Normally run INSIDE the live
container (the image ships /usr/bin/chromium), so the credentials come from
the container's own environment. Secrets (password, API key) are never
printed and no .env file is read.

Usage:
  ui-capture.py dashboard --out DIR --prefix NAME [--themes dark,light]
                [--prompt TEXT] [--auth auto|password|api-key]
                [--base-url http://127.0.0.1:8181] [--timeout 240]
  ui-capture.py <clear-input|sessions|formatting> --out DIR --prefix NAME
                [--auth ...] [--base-url ...] [--timeout 240]
  ui-capture.py <long-coding|long-research|long-coding-followup> --out DIR --prefix NAME
                --session-file PATH [--shot-every 600] [--timeout 10800]

Every PNG is written as OUT/<prefix>-<name>.png (dashboard: <name> ends in
-dark / -light, e.g. 28-home-dark.png with --prefix 28).

Authentication (--auth, default auto):
  password  sign in through the login form (#username/#password/#login-submit)
            with BOB_UI_USER (default: BOB_HARNESS_UI_USERNAME, then "admin")
            and BOB_UI_PASSWORD (default: BOB_HARNESS_UI_PASSWORD)
  api-key   exchange BOB_HARNESS_API_KEY for the session cookie
            (POST /api/login {"api_key": ...})
  auto      password when a password is set, else api-key
  The long scenarios always need BOB_HARNESS_API_KEY (their SSE tap and
  session polling use the X-API-Key header).

dashboard (live proof of every page, both themes):
  the login page; Home, Chat, Tasks, Jobs, Skills (opened through the
  sidebar, [data-testid=nav-<page>]); the sidebar collapsed; a chat turn
  (/help, /status and a short prompt, waiting for the [response] block);
  the chat with both panels collapsed; the sessions "Continue session?"
  dialog (cancelled, nothing is switched); a task and a job detail sheet
  when rows exist. Also writes OUT/<prefix>-chatlog.txt.
  Exit codes: 0 ok, 1 the prompt got no [response] (timeout or [error]),
  2 setup/login error.

Short scenarios (task harness-ui-improvements):
  clear-input  send "hi bob", capture just-sent + replied
  sessions     reply, reload, /sessions, /session "<SID>", continue
  formatting   reply, capture the chat log + full page, dump the log text

Long scenarios (task test-long-running-tasks, 30-120 min each):
  long-coding / long-research  /new, send the verbatim task prompt, write the
                               new SID to --session-file
  long-coding-followup         read the SID from --session-file, /session "<SID>",
                               send the dark-mode follow-up prompt
  All three record every SSE event of the session (local timestamps) to
  OUT/sse-events.jsonl and one line per route/status/state/final/shot to
  OUT/timeline.log (periodic "[status] ... running" ticks are bus-only, so the
  SSE file is the cadence proof), take a screenshot every --shot-every seconds
  and at the end, and dump OUT/chatlog.txt + OUT/session.json. Done means the
  session is idle/failed/agent_failed with an agent_final newer than the send.
  Exit codes: 0 ok, 1 failed run, 3 timeout, 2 setup error.
  Run them in the BACKGROUND with nohup (they outlive a tool-call timeout):
    docker exec -d bob-the-agent sh -c 'nohup /tmp/ui-venv/bin/python /tmp/ui-capture.py long-coding \
      --out /tmp/ui-captures/s1 --prefix s1 --session-file /tmp/ui-captures/s1.sid \
      > /tmp/ui-captures/s1.out 2>&1; echo "exit=$?" >> /tmp/ui-captures/s1.out'

Runner (from repo root):
  docker exec bob-the-agent sh -c 'test -n "$BOB_HARNESS_UI_PASSWORD" && echo password-present; test -n "$BOB_HARNESS_API_KEY" && echo key-present'
  docker exec bob-the-agent sh -c 'test -x /tmp/ui-venv/bin/python || uv venv /tmp/ui-venv --python 3.13; uv pip install --python /tmp/ui-venv/bin/python -q playwright==1.65.2'
  docker cp scripts/ui-capture.py bob-the-agent:/tmp/ui-capture.py
  docker exec bob-the-agent /tmp/ui-venv/bin/python /tmp/ui-capture.py dashboard --out /tmp/ui-captures --prefix 28
  docker cp bob-the-agent:/tmp/ui-captures/. docs/tasks/proof/28-refactor-web-ui/
If neither line prints, use `docker exec bob-the-agent with-contenv ...` instead.
Outside the container set BOB_UI_CHROMIUM to a Chromium binary (or leave it
unset to use Playwright's own browser) and pass --base-url.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

CHROMIUM = os.environ.get("BOB_UI_CHROMIUM", "/usr/bin/chromium")
SHORT_SCENARIOS = ("clear-input", "sessions", "formatting")
LONG_SCENARIOS = ("long-coding", "long-research", "long-coding-followup")
SID_RE = re.compile(r"[A-Z2-7]{8}")
TERMINAL_STATES = ("idle", "failed", "agent_failed")
THEMES = ("dark", "light")
PAGES = ("home", "chat", "tasks", "jobs", "skills")
DEFAULT_PROMPT = "Say hello in one short sentence."

# Stable selectors of the React dashboard (web/src, task 28).
LOG = "#chat-log"
PROMPT = "#chat-text"
SESSION_LABEL = "[data-testid=session-label]"
# command answers ([harness]) and failures ([error]) — the long scenarios
# count them to see a command's reply
RESULT_BLOCKS = f"{LOG} [data-testid=msg][data-type=harness], {LOG} [data-testid=msg][data-type=error]"
REPLY_BLOCKS = f"{LOG} [data-testid=msg][data-type=response], {LOG} [data-testid=msg][data-type=error]"

# Verbatim from docs/tasks/test-long-running-tasks.md (same strings as
# src/bob-harness/tests/test_router_pipelines.py SCENARIO1/2/3_FULL).
PROMPT_CODING = (
    "Create new Frontend + Backend project. Frontend needs to have authorization page, "
    "and home page with list of latest news. Frontend needs to be based on React with "
    "system design of your choice in order to already have some nice looking components. "
    "All data needs to come from Node.js backend. Backend does not need to have any "
    "database, and all data should be mock data with auth credentials configurable in "
    "config file as well as api endpoints serving mock data for news. Prepare "
    "implementation plan first, then do one round of code review on that plan, execute "
    "plan accoring to code review suggestions (if any), after final implementation do "
    "one more code review session and fixes if necessary. Use available agents."
)
PROMPT_RESEARCH = (
    "research latest news from global world, as well as from Poland, only news from last "
    "24 hours. Also check current stock markets (global, europe, poland), and perform "
    "analysis how found news can afect stock markets and Poland economy in next 30 days. "
    "Save final report as md file in results folder."
)
PROMPT_FOLLOWUP = (
    "do additional feature for the project: make dark mode for entire interface with "
    "buttom on top of the header page to stich between light and dark."
)


def local_now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def utc_now_z() -> str:
    """Same format as transcript ``ts`` (second precision, ``Z``)."""
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Recorder:
    """timeline.log writer (thread-safe, line-buffered)."""

    def __init__(self, out: Path) -> None:
        self._lock = threading.Lock()
        self._timeline = (out / "timeline.log").open("a", encoding="utf-8", buffering=1)

    def line(self, tag: str, text: str = "") -> None:
        one = " ".join(str(text).split())[:300]
        with self._lock:
            self._timeline.write(f"{local_now()} {tag} {one}".rstrip() + "\n")

    def close(self) -> None:
        with self._lock:
            self._timeline.close()


class SseTap(threading.Thread):
    """Records one session's SSE stream to sse-events.jsonl (auto-reconnects).
    Authenticated with the X-API-Key header in-process; the key is never
    written anywhere."""

    def __init__(self, base_url: str, key: str, sid: str, out: Path, rec: Recorder) -> None:
        super().__init__(daemon=True)
        self._url = f"{base_url}/api/chat/stream?session_id={sid}"
        self._key, self._rec = key, rec
        self._file = (out / "sse-events.jsonl").open("a", encoding="utf-8", buffering=1)
        self.stop = threading.Event()

    def run(self) -> None:
        while not self.stop.is_set():
            try:
                req = urllib.request.Request(
                    self._url, headers={"X-API-Key": self._key, "Accept": "text/event-stream"}
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    self._rec.line("SSE", "connected")
                    event: dict = {}
                    for raw in resp:
                        if self.stop.is_set():
                            return
                        line = raw.decode("utf-8", "replace").rstrip("\r\n")
                        if not line:
                            if event:
                                self._emit(event)
                            event = {}
                            continue
                        if line.startswith(":"):
                            continue
                        field, _, value = line.partition(":")
                        value = value[1:] if value.startswith(" ") else value
                        if field == "data":
                            event["data"] = event.get("data", "") + ("\n" if "data" in event else "") + value
                        elif field in ("event", "id"):
                            event[field] = value
            except Exception as exc:  # noqa: BLE001 — keep recording across drops
                if self.stop.is_set():
                    return
                self._rec.line("SSE", f"disconnected ({type(exc).__name__}); reconnecting")
                self.stop.wait(5)

    def _emit(self, event: dict) -> None:
        name = event.get("event", "message")
        data_raw = event.get("data", "")
        try:
            data = json.loads(data_raw)
        except ValueError:
            data = data_raw
        self._file.write(
            json.dumps({"local_ts": local_now(), "event": name, "id": event.get("id"), "data": data})
            + "\n"
        )
        if not isinstance(data, dict):
            return
        if name == "reply.chunk" and data.get("source") in ("status", "router", "system"):
            self._rec.line(str(data.get("source")).upper(), data.get("text") or "")
        elif name == "reply.final":
            meta = data.get("meta") or {}
            self._rec.line("FINAL", f"failed={bool(meta.get('failed'))} " + str(data.get("text") or "")[:200])
        elif name == "session.status":
            self._rec.line("STATE", f"{data.get('old')} -> {data.get('new')}")


def api_get(base_url: str, key: str, path: str) -> dict:
    req = urllib.request.Request(base_url + path, headers={"X-API-Key": key})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def wait_done(base_url: str, key: str, sid: str, sent_ts: str, timeout_s: int,
              shot_every_s: int, shot, rec: Recorder) -> tuple[dict, str]:
    """Poll /api/session until the session is terminal (idle/failed/agent_failed)
    AND has an agent_final newer than ``sent_ts``; progress screenshots every
    ``shot_every_s``. Returns (session json, "ok"|"failed"|"timeout")."""
    deadline = time.time() + timeout_s
    next_shot, n, data, last_state = time.time() + shot_every_s, 0, {}, None
    routed = False
    while time.time() < deadline:
        try:
            data = api_get(base_url, key, f"/api/session/{sid}?tail=500")
        except (urllib.error.URLError, OSError, ValueError) as exc:
            rec.line("POLL", f"error {type(exc).__name__}: {exc}")
            data = data or {}
        else:
            state = data.get("state")
            if state != last_state:
                rec.line("POLL", f"state={state}")
                last_state = state
            finals = [
                e for e in data.get("events", [])
                if e.get("kind") == "agent_final" and str(e.get("ts", "")) >= sent_ts
            ]
            newer = [e for e in data.get("events", []) if str(e.get("ts", "")) >= sent_ts]
            for e in newer:  # the route is published before the SSE tap connects
                if e.get("kind") == "router" and not routed:
                    routed = True
                    rec.line("ROUTE", json.dumps(e.get("data"), ensure_ascii=False))
            if state in TERMINAL_STATES and (finals or (state != "idle" and newer)):
                failed = state != "idle" or any(
                    (e.get("data") or {}).get("meta", {}).get("failed") for e in finals
                )
                return data, ("failed" if failed else "ok")
        if time.time() >= next_shot:
            n += 1
            name = f"progress-{n:02d}.png"
            try:
                shot(name)
                rec.line("SHOT", name)
            except Exception as exc:  # noqa: BLE001 — a missed shot must not end the run
                rec.line("SHOT", f"{name} failed: {exc}")
            next_shot += shot_every_s
        time.sleep(15)
    return data, "timeout"


def run_long(args, key: str, out: Path, page, send, results, wait_result, shot, path) -> int:
    """The long-running scenarios (see module docstring)."""
    rec = Recorder(out)
    sid_file = Path(args.session_file)
    tap = None
    try:
        if args.scenario == "long-coding-followup":
            sid = sid_file.read_text(encoding="utf-8").strip()
            if not SID_RE.fullmatch(sid):
                rec.line("ERROR", f"bad SID in {sid_file}")
                print(f"no valid SID in {sid_file}", file=sys.stderr)
                return 2
            prompt = PROMPT_FOLLOWUP
            send(f'/session "{sid}"')
            page.wait_for_function(
                "/resumed session|unknown session|is archived|busy \\(/"
                ".test(document.querySelector('#chat-log').innerText)",
                timeout=30000,
            )
            page.wait_for_timeout(1500)
            shot("0-resumed.png")
            if "resumed session" not in page.inner_text("#chat-log"):
                rec.line("ERROR", "session switch failed")
                print("session switch failed (see 0-resumed.png)", file=sys.stderr)
                return 2
            rec.line("RESUMED", sid)
            tap = SseTap(args.base_url, key, sid, out, rec)
            tap.start()
            time.sleep(1)
        else:
            prompt = PROMPT_CODING if args.scenario == "long-coding" else PROMPT_RESEARCH
            before = results()
            send("/new")
            wait_result(before)
            rec.line("NEW", "fresh session requested")
        sent_ts = utc_now_z()
        send(prompt)
        rec.line("SENT", prompt[:120])
        shot("1-sent.png")
        if args.scenario != "long-coding-followup":
            page.wait_for_function(
                "/session [A-Z2-7]{8}/.test(document.querySelector('[data-testid=session-label]').innerText)",
                timeout=120000,
            )
            match = SID_RE.search(page.inner_text("[data-testid=session-label]"))
            if not match:
                rec.line("ERROR", "no SID in the status line session label")
                return 2
            sid = match.group(0)
            sid_file.parent.mkdir(parents=True, exist_ok=True)
            sid_file.write_text(sid + "\n", encoding="utf-8")
            rec.line("SID", sid)
            tap = SseTap(args.base_url, key, sid, out, rec)
            tap.start()
        print(f"session {sid} sent at {sent_ts}", flush=True)
        data, outcome = wait_done(
            args.base_url, key, sid, sent_ts, args.timeout, args.shot_every, shot, rec
        )
        page.wait_for_timeout(3000)  # let the final render
        shot("9-final.png")
        Path(path("chatlog.txt")).write_text(page.inner_text("#chat-log"), encoding="utf-8")
        (out / "session.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        rec.line("DONE", f"outcome={outcome} state={data.get('state')}")
        print(f"session {sid} outcome={outcome} state={data.get('state')}", flush=True)
        return {"ok": 0, "failed": 1}.get(outcome, 3)
    finally:
        if tap is not None:
            tap.stop.set()
        rec.close()


def count(page, selector: str) -> int:
    return page.locator(selector).count()


def wait_more(page, selector: str, before: int, timeout_ms: int) -> None:
    """Wait until more than ``before`` elements match ``selector``."""
    page.wait_for_function(
        "([sel, n]) => document.querySelectorAll(sel).length > n",
        arg=[selector, before],
        timeout=timeout_ms,
    )


def settle(page, timeout_ms: int = 5000) -> None:
    """Let finite animations (sheet/dialog slide-ins) finish; never hangs on
    infinite ones (skeleton pulses, spinners)."""
    try:
        page.wait_for_function(
            "document.getAnimations().every(a => a.playState !== 'running'"
            " || a.effect?.getComputedTiming().iterations === Infinity)",
            timeout=timeout_ms,
        )
    except PlaywrightTimeoutError:
        pass
    page.wait_for_timeout(300)


def apply_theme(page, theme: str) -> None:
    """Switch through the sidebar theme select when the page has one (so the
    select shows the captured theme), else through the task-27 contract
    (window.bobTheme writes the bob_harness_theme cookie, e.g. on /login);
    then wait until <html data-theme> follows."""
    select = page.locator("[data-testid=theme-select]")
    if select.count() and select.first.is_visible():
        select.first.select_option(theme)
    else:
        page.evaluate("t => window.bobTheme.set(t)", theme)
    page.wait_for_function("t => document.documentElement.dataset.theme === t", arg=theme)


def resolve_auth(mode: str) -> tuple[str, str | None, str | None]:
    """(mode, user, secret) — the secret is never printed."""
    user = os.environ.get("BOB_UI_USER") or os.environ.get("BOB_HARNESS_UI_USERNAME") or "admin"
    password = os.environ.get("BOB_UI_PASSWORD") or os.environ.get("BOB_HARNESS_UI_PASSWORD")
    key = os.environ.get("BOB_HARNESS_API_KEY")
    if mode == "auto":
        mode = "password" if password else "api-key"
    if mode == "password":
        if not password:
            raise SystemExit("ui-capture: BOB_UI_PASSWORD / BOB_HARNESS_UI_PASSWORD is not set; cannot log in.")
        return mode, user, password
    if not key:
        raise SystemExit("ui-capture: BOB_HARNESS_API_KEY is not set in this environment; cannot log in.")
    return mode, None, key


def run_dashboard(args, page, login, shot, path, timeout_ms: int) -> int:
    """Every page in every theme + a real chat turn (see module docstring)."""
    base = args.base_url
    themes = [t for t in args.themes.split(",") if t]
    code = 0

    def nav(name: str) -> None:
        page.click(f"[data-testid=nav-{name}]")
        if name == "chat":
            page.wait_for_selector(PROMPT)
        else:
            page.wait_for_selector(f"[data-testid={name}-page]")

    def ready(name: str) -> None:
        """Soft-wait until the page shows data (or its error/empty state)."""
        waits = {
            "home": "[data-testid=gateway-status], [data-testid=home-error]",
            "tasks": "[data-testid=tasks-count], [data-testid=tasks-error]",
            "jobs": "[data-testid=jobs-count], [data-testid=jobs-error], [data-testid=jobs-unavailable]",
            "skills": "[data-testid=skills-count], [data-testid=skills-error], [data-testid=skills-empty]",
            "chat": "[data-testid=chat-banner]",
        }
        try:
            page.wait_for_selector(waits[name], timeout=15000)
        except PlaywrightTimeoutError:
            print(f"note: {name} page did not show data within 15s", flush=True)
        settle(page)

    def detail(theme: str, row: str, sheet: str, name: str) -> None:
        if count(page, row) == 0:
            print(f"note: no {name} rows, {name} detail skipped", flush=True)
            return
        page.locator(row).first.click()
        page.wait_for_selector(sheet)
        settle(page)
        shot(f"{name}-detail-{theme}.png")
        page.keyboard.press("Escape")
        page.wait_for_selector(sheet, state="detached")

    # 1. login page (before signing in), each theme
    page.goto(base + "/login")
    page.wait_for_selector("[data-testid=login-page]")
    for theme in themes:
        apply_theme(page, theme)
        settle(page)
        shot(f"login-{theme}.png")
    login()
    page.goto(base + "/")
    page.wait_for_selector("[data-testid=home-page]")

    # 2. a real chat turn in the first theme
    apply_theme(page, themes[0])
    nav("chat")
    ready("chat")
    for command in ("/help", "/status"):
        before = count(page, RESULT_BLOCKS)
        page.fill(PROMPT, command)
        page.press(PROMPT, "Enter")
        wait_more(page, RESULT_BLOCKS, before, 30000)
    before_reply = count(page, REPLY_BLOCKS)
    page.fill(PROMPT, args.prompt)
    page.press(PROMPT, "Enter")
    try:
        wait_more(page, REPLY_BLOCKS, before_reply, timeout_ms)
        last = page.locator(REPLY_BLOCKS).last
        if last.get_attribute("data-type") != "response":
            print("prompt answered with an [error] block", file=sys.stderr)
            code = 1
    except PlaywrightTimeoutError:
        print(f"no [response] within {args.timeout}s", file=sys.stderr)
        code = 1
    settle(page)
    Path(path("chatlog.txt")).write_text(page.inner_text(LOG), encoding="utf-8")

    # 3. chat states in every theme (theme switch keeps the log: no reload)
    for theme in themes:
        apply_theme(page, theme)
        settle(page)
        shot(f"chat-{theme}.png")
        page.click("[data-testid=sidebar-toggle]")
        page.click("[data-testid=sessions-collapse]")
        page.wait_for_selector("[data-testid=sessions-expand]")
        settle(page)
        shot(f"chat-panels-collapsed-{theme}.png")
        page.click("[data-testid=sessions-expand]")
        page.click("[data-testid=sidebar-toggle]")
        page.wait_for_selector("[data-testid=sessions-collapse]")
        try:
            page.wait_for_selector("[data-testid=session-row]", timeout=15000)
        except PlaywrightTimeoutError:
            print("note: no session rows, continue dialog skipped", flush=True)
        else:
            rows = page.locator("[data-testid=session-row][data-current=false]")
            (rows.first if rows.count() else page.locator("[data-testid=session-row]").first).click()
            page.wait_for_selector("[role=alertdialog][data-state=open]")
            settle(page)
            shot(f"sessions-dialog-{theme}.png")
            page.click("[data-testid=continue-cancel]")  # capture only: never switch
            page.wait_for_selector("[role=alertdialog]", state="detached")

    # 4. the other pages (+ details) in every theme
    for theme in themes:
        apply_theme(page, theme)
        for name in PAGES:
            if name == "chat":
                continue
            nav(name)
            ready(name)
            shot(f"{name}-{theme}.png")
            if name == "home":
                page.click("[data-testid=sidebar-toggle]")
                settle(page)
                shot(f"sidebar-collapsed-{theme}.png")
                page.click("[data-testid=sidebar-toggle]")
                settle(page)
            elif name == "tasks":
                detail(theme, "[data-testid=task-row]", "[data-testid=task-sheet]", "tasks")
            elif name == "jobs":
                detail(theme, "[data-testid=job-row]", "[data-testid=job-sheet]", "jobs")
    return code


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=["dashboard", *SHORT_SCENARIOS, *LONG_SCENARIOS])
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:8181")
    ap.add_argument("--timeout", type=int, default=None,
                    help="seconds; default 240 (dashboard/short scenarios) / 10800 (long scenarios)")
    ap.add_argument("--auth", choices=["auto", "password", "api-key"], default="auto",
                    help="login method (long scenarios also need BOB_HARNESS_API_KEY)")
    ap.add_argument("--themes", default=",".join(THEMES), help="dashboard: comma list of dark,light")
    ap.add_argument("--prompt", default=DEFAULT_PROMPT, help="dashboard: the short chat prompt")
    ap.add_argument("--session-file", help="long-coding/long-research: write the SID; followup: read it")
    ap.add_argument("--shot-every", type=int, default=600, help="long scenarios: progress screenshot period (s)")
    args = ap.parse_args()
    long_run = args.scenario in LONG_SCENARIOS
    if args.timeout is None:
        args.timeout = 10800 if long_run else 240
    if long_run and not args.session_file:
        print("--session-file is required for long scenarios", file=sys.stderr)
        return 2
    if any(t not in THEMES for t in args.themes.split(",") if t) or not args.themes.strip(","):
        print("--themes must be a comma list of dark,light", file=sys.stderr)
        return 2

    key = os.environ.get("BOB_HARNESS_API_KEY")
    if long_run and not key:
        print("BOB_HARNESS_API_KEY is not set in this environment; long scenarios need it.", file=sys.stderr)
        return 2
    try:
        auth_mode, user, secret = resolve_auth(args.auth)
    except SystemExit as exc:
        print(exc, file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    timeout_ms = args.timeout * 1000

    def path(suffix: str) -> str:
        return str(out / f"{args.prefix}-{suffix}")

    with sync_playwright() as pw:
        exe = CHROMIUM if CHROMIUM and Path(CHROMIUM).is_file() else None
        browser = pw.chromium.launch(executable_path=exe, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        def login() -> None:
            if auth_mode == "password":
                page.goto(args.base_url + "/login")
                page.wait_for_selector("#username")
                page.fill("#username", user or "admin")
                page.fill("#password", secret or "")
                page.click("#login-submit")
                try:
                    page.wait_for_selector("[data-testid=home-page]", timeout=30000)
                except PlaywrightTimeoutError:
                    raise SystemExit("ui-capture: password login failed (check the username/password)") from None
                return
            # API-key login: the response cookie lands in the shared context jar.
            resp = context.request.post(args.base_url + "/api/login", data={"api_key": secret})
            if not resp.ok:
                raise SystemExit(f"ui-capture: login failed (HTTP {resp.status})")

        def open_chat() -> None:
            page.goto(args.base_url + "/chat")
            page.wait_for_selector(PROMPT, timeout=30000)

        def send(text: str) -> None:
            page.fill(PROMPT, text)
            page.press(PROMPT, "Enter")

        def replies() -> int:
            return count(page, REPLY_BLOCKS)

        def wait_reply(before: int, soft_ms: int | None = None) -> None:
            """Wait for a NEW [response]/[error] block; soft = time out quietly."""
            try:
                wait_more(page, REPLY_BLOCKS, before, soft_ms or timeout_ms)
            except PlaywrightTimeoutError:
                if soft_ms is None:
                    raise
            page.wait_for_timeout(1000)

        def results() -> int:
            return count(page, RESULT_BLOCKS)

        def wait_result(before: int) -> None:
            wait_more(page, RESULT_BLOCKS, before, 30000)
            page.wait_for_timeout(500)

        def shot(suffix: str) -> None:
            page.screenshot(path=path(suffix), full_page=True)

        try:
            if args.scenario == "dashboard":
                code = run_dashboard(args, page, login, shot, path, timeout_ms)
                context.close()
                browser.close()
                print(f"captured dashboard into {out} (exit {code})")
                return code
            login()
            open_chat()
        except SystemExit as exc:
            print(exc, file=sys.stderr)
            return 2
        if long_run:
            code = run_long(args, key, out, page, send, results, wait_result, shot, path)
            context.close()
            browser.close()
            print(f"captured {args.scenario} into {out} (exit {code})")
            return code
        if args.scenario == "clear-input":
            before = replies()
            send("hi bob")
            shot("1-just-sent.png")
            wait_reply(before)
            shot("2-replied.png")
        elif args.scenario == "sessions":
            before = replies()
            send("hi bob")
            wait_reply(before)
            match = SID_RE.search(page.inner_text(SESSION_LABEL))
            sid = match.group(0) if match else "UNKNOWN0"
            page.reload()  # the session cookie survives: no redirect to /login
            page.wait_for_selector(PROMPT)
            page.wait_for_timeout(1000)
            shot("1-after-refresh.png")
            before = results()
            send("/sessions")  # answered server-side as a [harness]/[error] block, no agent run
            wait_result(before)
            shot("2-sessions.png")
            send(f'/session "{sid}"')
            # a switch clears the log, so wait for the header text instead of a count
            page.wait_for_function(
                "/resumed session|unknown session|is archived|busy \\(/"
                f".test(document.querySelector('{LOG}').innerText)",
                timeout=30000,
            )
            page.wait_for_timeout(1500)  # let the history replay render
            shot("3-session-resume.png")
            send("what did I say first?")
            wait_reply(replies(), soft_ms=timeout_ms)
            shot("4-continued.png")
        else:  # formatting
            before = replies()
            send("hi bob")
            wait_reply(before)
            page.locator(LOG).screenshot(path=path("1-chat.png"))
            shot("2-full.png")
            Path(path("chatlog.txt")).write_text(page.inner_text(LOG), encoding="utf-8")
        context.close()
        browser.close()
    print(f"captured {args.scenario} into {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
