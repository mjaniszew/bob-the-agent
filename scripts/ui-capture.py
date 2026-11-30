"""Live gateway web-UI screenshot scenarios (Playwright + the image's Chromium).

Runs INSIDE the live container so the login key comes from the container's own
BOB_HARNESS_API_KEY env. The key is never printed and no .env file is read.

Usage:
  ui-capture.py <clear-input|sessions|formatting> --out DIR --prefix NAME
                [--base-url http://127.0.0.1:8181] [--timeout 240]

Runner (from repo root):
  docker exec bob-the-agent sh -c 'test -n "$BOB_HARNESS_API_KEY" && echo key-present'
  docker exec bob-the-agent sh -c 'test -x /tmp/ui-venv/bin/python || uv venv /tmp/ui-venv --python 3.13; uv pip install --python /tmp/ui-venv/bin/python -q playwright==1.65.2'
  docker cp scripts/ui-capture.py bob-the-agent:/tmp/ui-capture.py
  docker exec bob-the-agent /tmp/ui-venv/bin/python /tmp/ui-capture.py <scenario> --out /tmp/ui-captures --prefix <prefix>
  docker cp bob-the-agent:/tmp/ui-captures/. docs/tasks/proof/harness-ui-improvements/
If key-present does not print, use `docker exec bob-the-agent with-contenv ...` instead.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

CHROMIUM = "/usr/bin/chromium"


def _answer_dialog(dialog, key):
    """Answer only the API-key prompt; dismiss anything else."""
    if dialog.type == "prompt" and "API key" in dialog.message:
        dialog.accept(key)
    else:
        dialog.dismiss()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("scenario", choices=["clear-input", "sessions", "formatting"])
    ap.add_argument("--out", required=True)
    ap.add_argument("--prefix", required=True)
    ap.add_argument("--base-url", default="http://127.0.0.1:8181")
    ap.add_argument("--timeout", type=int, default=240)
    args = ap.parse_args()

    key = os.environ.get("BOB_HARNESS_API_KEY")
    if not key:
        print("BOB_HARNESS_API_KEY is not set in this environment; cannot log in.", file=sys.stderr)
        return 2
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    timeout_ms = args.timeout * 1000

    def path(suffix: str) -> str:
        return str(out / f"{args.prefix}-{suffix}")

    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        page = context.new_page()
        page.on("dialog", lambda dialog: _answer_dialog(dialog, key))

        def login() -> None:
            page.goto(args.base_url + "/")
            page.wait_for_selector("text=signed in: cookie issued", timeout=30000)

        def send(text: str) -> None:
            page.fill("#chat-text", text)
            page.click("#chat-form button[type=submit]")

        def wait_reply() -> None:
            page.wait_for_function(
                "document.querySelector('#chatlog').innerText.includes('Messages:')",
                timeout=timeout_ms,
            )
            page.wait_for_timeout(1000)

        def footers() -> int:
            return page.evaluate(
                "document.querySelector('#chatlog').innerText.split('Messages:').length - 1"
            )

        def settle(before: int, soft_ms: int = 90000) -> None:
            """Wait for a NEW agent reply (more footers) — soft: time out
            quietly after soft_ms."""
            try:
                page.wait_for_function(
                    "document.querySelector('#chatlog').innerText.split('Messages:').length - 1 > "
                    + str(before),
                    timeout=soft_ms,
                )
            except PlaywrightTimeoutError:
                pass
            page.wait_for_timeout(1500)

        def results() -> int:
            return page.locator("#chatlog .command-result, #chatlog .msg-harness, #chatlog .msg-error").count()

        def wait_result(before: int) -> None:
            page.wait_for_function(
                "document.querySelectorAll('#chatlog .command-result, #chatlog .msg-harness, #chatlog .msg-error').length > "
                + str(before),
                timeout=30000,
            )
            page.wait_for_timeout(500)

        def shot(suffix: str) -> None:
            page.screenshot(path=path(suffix), full_page=True)

        login()
        if args.scenario == "clear-input":
            send("hi bob")
            shot("1-just-sent.png")
            wait_reply()
            shot("2-replied.png")
        elif args.scenario == "sessions":
            send("hi bob")
            wait_reply()
            match = re.search(r"[A-Z2-7]{8}", page.inner_text("#session-label"))
            sid = match.group(0) if match else "UNKNOWN0"
            page.reload()  # cookie + sessionStorage survive: no new login prompt
            page.wait_for_selector("#chat-form")
            page.wait_for_timeout(1000)
            shot("1-after-refresh.png")
            before = results()
            send("/sessions")  # answered server-side: a .command-result (pre-ui3) or a [harness]/[error] block, no agent run
            wait_result(before)
            shot("2-sessions.png")
            send(f'/session "{sid}"')
            # a switch clears the log (ui3), so wait for the header text instead of a count
            page.wait_for_function(
                "/resumed session|unknown session|is archived|busy \\(/"
                ".test(document.querySelector('#chatlog').innerText)",
                timeout=30000,
            )
            page.wait_for_timeout(1500)  # let the history replay render
            shot("3-session-resume.png")
            send("what did I say first?")
            settle(footers(), soft_ms=timeout_ms)
            shot("4-continued.png")
        else:  # formatting
            send("hi bob")
            wait_reply()
            page.locator(".pane").first.screenshot(path=path("1-chat.png"))
            shot("2-full.png")
            Path(path("chatlog.txt")).write_text(page.inner_text("#chatlog"), encoding="utf-8")
        context.close()
        browser.close()
    print(f"captured {args.scenario} into {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
