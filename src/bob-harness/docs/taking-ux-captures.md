# Taking UX captures (screenshots)

This document explains how to capture screenshots of the bob-harness gateway
UI for documentation and regression review. The DOM flow below is the
scripted login -> chat -> task board -> answer path; every step corresponds
to a DOM state that `tests/test_gateway_v2_surface.py::test_screenshot_ready_e2e`
pins on the static page (`bob_harness/gateway/ui.py` `PAGE`).

## Prerequisites

Bring the gateway up the same way the host smoke script does:

```bash
scripts/host-smoke.sh   # build/up + /healthz poll + smoke checks
```

or manually:

```bash
docker compose up -d agent      # UI served by bob_harness.gateway.app (compose service "agent", compose.yaml:56)
curl -fsS http://127.0.0.1:8181/healthz
```

The gateway base URL below is `http://127.0.0.1:8181` (the compose loopback publish, compose.yaml:63).

## 1. Login (form login; API-key login for scripts)

Browser: open the base URL; unauthenticated visitors are redirected to
`/login`. Fill the username and password (`BOB_HARNESS_UI_USERNAME` /
`BOB_HARNESS_UI_PASSWORD`) and submit; the chat page opens with a session
cookie (an opaque random token; no password or key is kept in the browser).
Capture the login form, the error line and the logged-in chat view.

Scripted (no password needed): exchange the API key for the cookie.

```bash
curl -fsS -c /tmp/bob-cookies.txt -H 'Content-Type: application/json' \
  -d '{"api_key": "<BOB_API_KEY>"}' http://127.0.0.1:8181/api/login
```

## 2. Chat

Type a message into the chat form (`id="chat-form"`, input
`id="chat-text"`) and submit; output streams into `id="chatlog"
(class="panecols")`. Capture mid-stream and after the final message for the
chat pane states.

Check that the capture shows typed, timestamped (`HH:MM:SS`) blocks:
`[you]`, `[routed to <agent>]` (once per turn), `[response]`, `[info]`
(hermes session footer, grey monospace block), `[tool]` (`┊ ...` /
`↻ Resumed session ...`), `[error]` and `[harness]` (command output). No
streamed text may be duplicated once the final reply has replaced the
transient block. The chat log uses `.msg-*` classes (`.msg-user`,
`.msg-router`, `.msg-response`, `.msg-info`, `.msg-tool`, `.msg-error`,
`.msg-harness`, `.msg-streaming`); the old `.line` and `.route-line`
classes no longer exist, so update any selectors that used them.

## 3. Task board

The tasks pane is a live htmx poller: `id="tasks"` issues
`hx-get="/api/tasks"` on `load, every 5s` and swaps `innerHTML`. Wait for at
least one poll cycle so the board is populated:

```bash
sleep 6
```

Capture the task board state. Each task row carries an answer form posting
to the answer endpoint (see the `data-answer-swap` attribute on the tasks
div, which advertises the htmx swap source used by the answer form).

## 4. Answer flow

Fill an answer form on a WAITING_INPUT task and submit; the answer POSTs to
`/api/tasks/answer/<task_id>`, the gate unblocks, and the task resumes
(WAITING_INPUT -> RUNNING). Capture the answered state and the resumed
run.

## 5. Fallback banner + reset affordance

When the relay/model is unreachable the page shows the fallback banner
`id="fallback-banner"` with the reset affordance `id="reset-banner"`.
Force it by stopping the backend relay, capture the banner, then press
reset and capture the recovered state.

## Session/materials panes

`sessions` (`/api/sessions`, every 5s) and `materials` (`/materials`, every
30s) panes poll like tasks; capture them populated for the full-board shot.

## SCREENSHOTS checklist

For each capture above, save under `docs/captures/` with a dated name, e.g.
`docs/captures/2026-11-25-login.png`, `...-chat-stream.png`,
`...-task-board.png`, `...-answer-resume.png`, `...-fallback-banner.png`.
Screenshot tooling: any headless browser works, e.g.

```bash
chromium --headless --disable-gpu --window-size=1280,900 \
  --screenshot=docs/captures/task-board.png http://127.0.0.1:8181/
```

After login the cookie jar from the exchange must be used by the browser
profile; DOM-state assertions (the pinned ids above) are the source of
truth that the page is in a capturable state before each screenshot.

## Scripted captures (`scripts/ui-capture.py`)

Scenarios `clear-input`, `sessions` and `formatting` run inside the live
container (the key comes from its own `BOB_HARNESS_API_KEY`; it is never printed):

```bash
docker exec bob-the-agent sh -c 'test -n "$BOB_HARNESS_API_KEY" && echo key-present'
docker exec bob-the-agent sh -c 'test -x /tmp/ui-venv/bin/python || uv venv /tmp/ui-venv --python 3.13; uv pip install --python /tmp/ui-venv/bin/python -q playwright==1.65.2'
docker cp scripts/ui-capture.py bob-the-agent:/tmp/ui-capture.py
docker exec bob-the-agent /tmp/ui-venv/bin/python /tmp/ui-capture.py clear-input --out /tmp/ui-captures --prefix ui1-after
docker cp bob-the-agent:/tmp/ui-captures/. docs/tasks/proof/harness-ui-improvements/
```

Note: `/tmp/ui-venv` in the live container is temporary and is lost when the container is recreated; re-run the install line above.

The hermetic browser tests (`tests/ui_browser/`) also write screenshots to
`src/bob-harness/.ui-shots/` when `BOB_UI_SHOTS` is set.
