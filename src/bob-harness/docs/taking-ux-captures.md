# Taking UX captures (screenshots)

This document explains how to capture screenshots of the bob-harness web
dashboard (the React SPA from task 28, source `src/bob-harness/web/`) for
documentation and regression review. Two tools exist:

- **Hermetic:** the Playwright e2e suite (`tests/ui_browser/`), against a
  test gateway with seeded data and a scripted fake agent. No stack, no
  secrets.
- **Live:** `scripts/ui-capture.py`, against the running `agent` container
  with real agent runs.

`tests/test_gateway_v2_surface.py::test_screenshot_ready_e2e` checks that
the served `index.html` mounts on `#root` and loads its hashed
`/assets/*.js` bundle, which is the state needed before any capture.

## Prerequisites

The bundle must be built. The image builds it in its Node stage. For a
source checkout run:

```bash
scripts/web.sh build   # -> src/bob-harness/bob_harness/gateway/static/app/ (gitignored)
```

Without the bundle every page answers `503 web UI not built — run scripts/web.sh build`.

For live captures bring the stack up the same way the host smoke script does:

```bash
scripts/host-smoke.sh   # build/up + /healthz poll + smoke checks
```

or manually:

```bash
docker compose up -d agent      # UI served by bob_harness.gateway.app (compose service "agent")
curl -fsS http://127.0.0.1:8181/healthz
```

The gateway base URL below is `http://127.0.0.1:8181` (the compose loopback publish).

## Stable selectors

Captures and tests wait on these ids/test ids (they are part of the UI
contract; keep them when changing components):

| Area | Selector |
|------|----------|
| Login form | `#username`, `#password`, `#login-submit`, `[data-testid=login-page]`, `[data-testid=login-error]`, `[data-testid=login-unconfigured]` |
| Layout | `[data-testid=sidebar]`, `[data-testid=sidebar-toggle]`, `[data-testid=nav-home\|nav-chat\|nav-tasks\|nav-jobs\|nav-skills]`, `[data-testid=page-title]`, `[data-testid=theme-select]`, `[data-testid=logout]` |
| Pages | `[data-testid=home-page]`, `[data-testid=chat-page]`, `[data-testid=tasks-page]`, `[data-testid=jobs-page]`, `[data-testid=skills-page]` |
| Chat | `#chat-text` (the `❯` prompt; Enter sends), `#chat-log` (role=log), `[data-testid=msg]` with `data-type` = `user\|router\|response\|info\|tool\|status\|harness\|error\|streaming`, `[data-testid=status-line]`, `[data-testid=session-label]`, `[data-testid=stream-status]`, `[data-testid=fallback-banner]` |
| Sessions panel | `[data-testid=sessions-panel]`, `[data-testid=sessions-collapse]`, `[data-testid=sessions-expand]`, `[data-testid=sessions-new]`, `[data-testid=sessions-refresh]`, `[data-testid=session-row]` (`data-session-id`, `data-current`), dialog `[role=alertdialog]` with `[data-testid=continue-confirm]` / `[data-testid=continue-cancel]` |
| Tasks | `[data-testid=task-row]`, `[data-testid=task-filter]`, `[data-testid=task-sheet]`, `[data-testid=answer-input]`, `[data-testid=answer-submit]` |
| Jobs | `[data-testid=job-row]`, `[data-testid=job-sheet]`, `[data-testid=job-payload]`, `[data-testid=job-runs]`, `[data-testid=jobs-unavailable]` |
| Skills | `[data-testid=skill-card]`, `[data-testid=skills-search]` |

The theme is switched with `window.bobTheme.set('dark'|'light'|'system')`
(or the `bob_harness_theme` cookie before load). Wait for
`document.documentElement.dataset.theme` to match before a capture. Sheets
and dialogs slide in, so wait for their animations to finish first
(`document.getAnimations()`).

## What to capture

1. **Login:** the form, the error line after a wrong password, and the
   "not configured" hint (`BOB_HARNESS_UI_PASSWORD` unset).
2. **Home:** stat cards, agents, router counters and system usage. Also
   capture the sidebar collapsed to icons.
3. **Chat:** send `/help`, `/status` and a short prompt, then wait for the
   `[response]` block. Check that the capture shows typed, timestamped
   (`HH:MM:SS`) blocks: `[you]`, `[routed to <agent>]` (once per turn),
   `[response]`, `[info]` (hermes session footer, monospace block),
   `[tool]` (`┊ ...` / `↻ Resumed session ...`), `[status]`, `[error]` and
   `[harness]` (command output). No streamed text may be duplicated once
   the final reply has replaced the transient block. Also capture both
   panels collapsed.
4. **Sessions dialog:** click a session row; the *Continue session ‹title›?*
   dialog opens. **Cancel** for a capture; **Continue** sends
   `/session "<id>"` (the log clears and replays that session).
5. **Tasks:** the table, then a row's detail sheet. A `WAITING_INPUT` task
   shows the answer box. Submitting it POSTs `/api/tasks/answer/<task_id>`
   and the task resumes (WAITING_INPUT -> RUNNING).
6. **Jobs:** the table, then a row's detail sheet (schedule, next run,
   payload summary, last runs).
7. **Skills:** the card grid (optionally filtered with the search box).

Capture every screen in **dark** and **light**.

## SCREENSHOTS checklist

- Hermetic: `BOB_UI_SHOTS=<dir>` makes the e2e suite write
  `28-<page>-<theme>.png` (login, home, sidebar-collapsed, chat,
  chat-panels-collapsed, sessions-dialog, tasks, tasks-detail, jobs,
  jobs-detail, skills; each `-dark` and `-light`). The suite also fails on
  dark-mode defects (white surfaces, text contrast below 3:1). The test runner
  sets `BOB_UI_SHOTS=/app/bob-harness/.ui-shots`, so the files land in
  `src/bob-harness/.ui-shots/`:

  ```bash
  scripts/web.sh build
  docker run --rm --entrypoint /bin/bash -v "$PWD/src/bob-harness:/app/bob-harness" \
    -v "$PWD/scripts:/app/scripts:ro" -v "$PWD/docs:/docs:ro" -v "$PWD/scripts:/scripts:ro" \
    -v bob-pytest-venv:/tmp/bob-harness-venv -e BOB_UI_SHOTS=/app/bob-harness/.ui-shots \
    bob-the-agent:latest /app/scripts/dev-incontainer-tests.sh tests/ui_browser/test_screenshots.py
  ```

- Live: `scripts/ui-capture.py dashboard` writes the same set as
  `<prefix>-<page>-<theme>.png`, plus `<prefix>-chatlog.txt` (see below).
  Task/job detail shots are skipped when there are no rows.

Proof screenshots go under `docs/tasks/proof/<task>/` (not committed).

## Scripted live captures (`scripts/ui-capture.py`)

The script runs inside the live container (it uses the image's
`/usr/bin/chromium`). It logs in with the container's own credentials, and
never prints them:

- `--auth password`: the login form, with `BOB_UI_USER` / `BOB_UI_PASSWORD`
  (defaulting to `BOB_HARNESS_UI_USERNAME` (or `admin`) /
  `BOB_HARNESS_UI_PASSWORD`).
- `--auth api-key`: exchanges `BOB_HARNESS_API_KEY` for the session cookie
  (`POST /api/login {"api_key": ...}`).
- `--auth auto` (default): password when one is set, otherwise the API key.

```bash
docker exec bob-the-agent sh -c 'test -n "$BOB_HARNESS_UI_PASSWORD" && echo password-present; test -n "$BOB_HARNESS_API_KEY" && echo key-present'
docker exec bob-the-agent sh -c 'test -x /tmp/ui-venv/bin/python || uv venv /tmp/ui-venv --python 3.13; uv pip install --python /tmp/ui-venv/bin/python -q playwright==1.65.2'
docker cp scripts/ui-capture.py bob-the-agent:/tmp/ui-capture.py
docker exec bob-the-agent /tmp/ui-venv/bin/python /tmp/ui-capture.py dashboard --out /tmp/ui-captures --prefix 28
docker cp bob-the-agent:/tmp/ui-captures/. docs/tasks/proof/28-refactor-web-ui/
```

If neither check prints, use `docker exec bob-the-agent with-contenv ...`.
Scenarios:

- `dashboard`: the login page, every page through the sidebar, the
  collapsed sidebar and panels, a chat turn (`/help`, `/status`, then
  `--prompt`, default "Say hello in one short sentence."), the sessions
  dialog (cancelled, so nothing is switched) and task/job details, in every
  theme of `--themes` (default `dark,light`). Exit 1 when the prompt gets
  no `[response]` within `--timeout` (default 240 s).
- `clear-input`, `sessions`, `formatting`: the short chat scenarios from the
  harness-ui-improvements task.
- `long-coding`, `long-research`, `long-coding-followup`: the multi-phase
  pipeline runs (need `BOB_HARNESS_API_KEY` and `--session-file`; see the
  script header for the background `nohup` form).

Note: `/tmp/ui-venv` in the live container is temporary and is lost when
the container is recreated; re-run the install line above. Outside the
container, set `BOB_UI_CHROMIUM` to a Chromium binary (or leave it unset to
use Playwright's own browser) and pass `--base-url`.
