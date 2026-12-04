# Architecture Overview

This document describes the architecture of Bob The Agent system.

## Container Architecture

The system runs as a single container managed by Docker Compose. The orchestrator is the **Python bob-harness** (pydantic-AI-based, gateway :8181) that delegates to two Hermes profiles (`researcher`, `simple`) and OpenCode CLI via one-shot subprocesses — there is no messaging transport and no per-agent container. It shares a common Ollama model provider and SearXNG search engine with the infra containers. The image is `bob-the-agent:latest`, built from `dockerfiles/Dockerfile.hermes` (based on the official Hermes Agent image `nousresearch/hermes-agent:v2026.9.14`, Hermes v0.21.3).

```
┌─────────────────────────────────────────────────────────────────────────┐
│                           Docker Compose                                │
│                                                                         │
│  ┌───────────┐                                                          │
│  │  ollama   │                                                          │
│  │  :11434   │                                                          │
│  │  LLM      │                                                          │
│  │ Inference │                                                          │
│  └─────┬─────┘                                                          │
│        │                                                                 │
│  ┌─────┴──────────────────────────────────────────────────────┐         │
│  │  agent (single container)                                   │         │
│  │                                                             │         │
│  │  Python bob-harness (the orchestrator; task 22 replaces the old │         │
│  │  gateway; replaces the old "main"-profile orchestration):  │         │
│  │  ├─ gateway (:8181, React dashboard SPA, login +           │         │
│  │  │   X-API-Key auth; theme switch system/light/dark)        │         │
│  │  ├─ pydantic-AI router brain (hermes vs opencode + profile)  │        │
│  │  ├─ Discord bot (single identity, bob-harness-owned)            │         │
│  │  └─ taskloop + scheduler (inbox queue, cron jobs)           │         │
│  │                                                             │         │
│  │  Hermes profiles (/opt/data/hermes/profiles/):                     │         │
│  │  ┌────────────┐ ┌────────────┐                              │         │
│  │  │ researcher │ │ simple     │                              │         │
│  │  │ research   │ │ simple     │                              │         │
│  │  │ specialist │ │ tasks      │                              │         │
│  │  └────────────┘ └────────────┘                              │         │
│  │  called via `hermes -p <profile> chat --oneshot`            │         │
│  │  (one-shot subprocess per run; always a provisioned profile)│         │
│  │  OpenCode CLI = coding engine (`opencode run`, workdir      │         │
│  │  under /app/projects)                                        │        │
│  └─────────────────────────────────────────────────────────────┘         │
│                                                                         │
│  ┌──────────────────────────────────────────────────┐                   │
│  │          SearXNG + Valkey                          │                   │
│  │  ┌──────────┐       ┌──────────┐                  │                   │
│  │  │ searxng  │◄──────│  valkey  │                  │                   │
│  │  │  :8888   │       │  :6379   │                  │                   │
│  │  │Web Search│       │  Cache   │                  │                   │
│  │  └──────────┘       └──────────┘                  │                   │
│  └──────────────────────────────────────────────────┘                   │
│                                                                         │
│  ┌──────────────────────────────────────────────────────────────┐       │
│  │                      Docker Volumes                           │       │
│  │  - ollama_data (models)                                      │       │
│  │  - searxng_config, searxng_data (search engine)              │       │
│  │  - valkey_data (cache)                                       │       │
│  │  - ./volumes/agent (single agent workspace: bob-harness state │       │
│  │    under bob-harness/, profiles under hermes/profiles/)                │       │
│  │  - ./volumes/projects (shared project workspace, opencode   │       │
│  │    workdir root)                                             │       │
│  │  - ./volumes/results (task outputs)                          │       │
│  └──────────────────────────────────────────────────────────────┘       │
└──────────────────────────────────────────────────────────────────────────┘
```

### In-process Delegation

Agents are invoked **in-process** as one-shot subprocesses — there is no messaging layer. The bob-harness router (`RouterBrain`) picks the agent + hermes profile; the adapter runs the CLI directly:

- **Hermes**: `hermes -p <profile> chat --oneshot --query-file <tmpfile> ...` (task 22: ALWAYS a provisioned profile — `simple` for quick chat/simple tasks, `researcher` for research/analysis; the router LLM picks with keyword fallbacks and `agents.hermes.default_profile` as the safety net)
- **OpenCode**: `opencode run <prompt> --format json ...` inside a validated workdir under `/app/projects` (task-inbox tasks carry their own workdir; chat/Discord/scheduled runs get `/app/projects/bob-harness-sessions/<session-id>`)
- **File handoff / results**: task result files land under the task dir (`tasks/<id>/result.md`); `/app/results` (mounted at `./volumes/results`) remains the payload drop for handoff-style flows

Per-run timeouts live in the bob-harness config (`agents.*.timeout_s`, `agents.hermes.profile_timeouts`), enforced by the adapter watchdog (process-group kill). Runs are streamed into the session transcript and recorded in the runs ledger (`runs_ledger.jsonl`, incl. `cancelled by harness: <reason>` rows). A chat turn is either ONE adapter run or, when the turn is a multi-phase pipeline, a `PipelineRunner` that chains several adapter runs behind the same `AgentRun` protocol (see [Multi-phase pipelines](#multi-phase-pipelines)).

### Harness command layer

Slash commands are executed by the harness itself (`bob_harness/commands/`), before routing; they are never sent to the router or an agent. Every surface calls `CommandRegistry.dispatch(text, ctx)`; `None` means "not a command" and normal routing continues.

```
web  POST /api/chat ─┐   CommandRegistry.dispatch(text, ctx)
discord on_message ──┼──▶ parse → Command.handler(ctx, args) ──▶ CommandResult
terminal cli.main ───┘   (None => not a command => normal routing)
                          text, ok, data, switch_session, new_session
```

- Built-ins (`commands/builtin.py`): `/help`, `/sessions`, `/session "<id>"`, `/new` (web + Discord only), `/clear [id|status]`, `/status` (`commands/status.py`), `/stop` (web + Discord only; the terminal answers `/stop is not available in terminal — run /stop from the web UI or Discord`). See [Running sessions](#running-sessions).
- Parsing: `/<name>` (letter, then letters/digits/`_`/`-`) followed by whitespace+args or end of text. `/foo` is an error result ("unknown command /foo — try /help"); `/etc/hosts what is this` is not command-shaped and goes to the agent.
- Handlers are read-only over the session store, except `/clear`. They return intents, which each surface applies:
  - `switch_session`: web pins the session id and SSE stream; Discord rebinds the channel to that session; terminal only prints the history. Switching to or away from a running session is allowed (see [Running sessions](#running-sessions)); the reply then also carries an `agent running: …` line and `data.run`.
  - `new_session`: web unpins the session; Discord runs its `/new` flow (archive + thread). From `/clear` (the caller's current session was deleted, or was already gone), Discord calls `DiscordBot._start_fresh` directly instead: no archive step, a fresh thread/session whose `note` event records the deleted id under the key `cleared` (`/new` uses `prior`); the `/clear` result line is posted first. `result.data["cleared"]` lists the deleted ids so Discord drops their channel bindings.
- `/clear` (`_clear`): no argument = the caller's current session (never a status lookup; the terminal has no current session, so it is a usage error there); otherwise a status name (case-insensitive, any `session.STATES` member; `archived` also matches `meta.archived`) wins over the 8-char id shape. Busy statuses (`session.BUSY_STATES` = `routing`, `agent_running`, `relaying`) are refused outright; bulk clears skip sessions that are busy at delete time and report `(N busy, skipped)`. Untrusted Discord only sees Discord sessions (same `_visible()` rule as `/sessions`); an invisible or missing id reads as `unknown session: <id>`. An `OSError` while removing reads as `could not delete session <id>: <reason>`.
- `SessionManager.delete(id)` (synchronous): validates the id (8 chars `A-Z2-7`), refuses a symlinked or meta-less dir (`ValueError`), raises `SessionBusyError` (an `errors.ConfigError`, so the gateway's `except ValueError` → 404 paths never swallow it) when the cached `Session` OR the on-disk `meta.json` is in a busy state, then atomically `os.rename`s `sessions/<ID>/` to `<data_dir>/state/trash/<ID>-<uuid hex>` (same filesystem; an `OSError` here propagates with nothing deleted and the session fully live). Only after the move does it tombstone the cached instance (`Session.mark_deleted()`: later transcript/meta writes log `write after delete ignored` and do nothing, so `persist` never re-creates the dir) and evict it from the registry; finally it `shutil.rmtree`s the trash copy, where a failure only logs a warning naming the leftover path (the session is already gone, so `/clear` still succeeds). Boot replay walks only `sessions/`, so leftover trash never confuses it and no session is ever left half-deleted without `meta.json`. Not deleted: results under `/app/results`, project workdirs under `/app/projects`, task queue records, `session_link` lines in other sessions.
- Cross-process: the terminal CLI deletes on disk only. The gateway evicts a cached session whose `meta.json` vanished lazily: `get_or_create(id)` raises `unknown session id` (web 404), `find_by_channel` skips and evicts it. The task loop's restored-gate path falls back to a fresh task session titled `T<id>: <title> (resumed after session cleared)` when the parked session was cleared. Known limitation: a terminal-CLI delete is not atomic against a gateway turn that starts at the same moment (the busy check and the move run in different processes; tiny window). Inside the gateway the check and the removal cannot interleave with a turn.
- Terminal: `bob_harness/cli.py` behind `/usr/local/bin/bob-harness` (`src/scripts/bob-harness-cli.sh`), run as `docker exec bob-the-agent bob-harness sessions`; drops to `hermes` via `setpriv`.
- Adding a command: write `async def handler(ctx, args) -> CommandResult` and call `registry.register(name, handler, usage=..., summary=..., surfaces=...)` in `builtin.default_registry()`. `/help` is generated from the registry, per surface.
- Pattern: follows the Pax slash-command pattern (Pydantic AI's Pax TUI: a registry plus a generated `/help`). Pax itself is not used, since it is a standalone TUI with its own session store.

#### `reply.final` payload and message formatting

The hermes one-shot CLI appends a session footer (and may print progress lines) to every reply. The split happens server-side in `bob_harness/gateway/reply_format.split_reply`, applied through `reply_format.with_split` by both relay loops (`gateway/app.py` for web runs, `gateway/discord_bot.py` for Discord runs):

- `reply.final.text` is unchanged: the full reply, which Discord and other consumers keep using (the text sent to Discord is the full reply).
- `reply.final.meta` additionally carries `response` (user-facing answer), `info` (the session footer or `null`) and `activity` (list of `┊ ...` / `↻ Resumed session ...` lines; a resume line that hermes wrapped is joined back into one entry). Failed finals are not split.
- The footer starts at the last `Resume this session with:` line that is followed only by `hermes ...` command lines / footer keys (otherwise at a trailing `Session:`/`Messages:` key block); blank lines around the response are dropped, its indentation is kept.
- The same `meta` is persisted in `agent_final` transcript events, for web and Discord runs alike.
- `GET /api/session/{id}` enriches older transcripts that lack the split, read-side, with the same function.
- The web UI renders `response` / `info` / `activity` as separate typed blocks (an empty reply shows `[response] (empty reply)`); `/session` history text (`commands/builtin.py`, Discord and terminal) shows only the response part and skips empty replies.
- Web UI theme (task 27, kept by task 28): the colour theme is purely client-side. A synchronous inline `<head>` script in the SPA's `index.html` runs before first paint (no flash), reads the `bob_harness_theme` cookie (`system|light|dark`, anything else = `system`), resolves `system` via `prefers-color-scheme` (re-resolved live on OS change) and sets `<html data-theme data-theme-mode>` plus the `dark` class. The theme selector in the sidebar calls `window.bobTheme.set`. There is no route for it, and the server never reads the cookie. See [Web dashboard (task 28)](#web-dashboard-task-28).
- The web route line and the fallback notice come from the JSON `POST /api/chat` answer (`route`, `fallback`), not from the SSE stream. A web `/session` switch clears the chat log and replays only the target session.

### Running sessions

A session whose agent run is still in progress can be resumed, questioned, extended and stopped from every surface. Nothing in the session core locks a running session; what used to refuse switches (`_SWITCHABLE_STATES`) and messages (409 `busy`) was surface policy and is gone.

- **`RunRegistry`** (`bob_harness/runs.py`) lives on the shared `SessionManager` as `manager.runs`, so the web gateway and the Discord bot see the same entries. One entry (`RunInfo`) per gateway-owned run: the asyncio task (`None` for a placeholder or a continuation), agent, pipeline, surface, start time, last `[status]` line, a FIFO of queued user messages, `cancel_reason` (set by `/stop`) and `settling`.
- **`run.json` snapshot** in `sessions/<ID>/` (`{agent, pipeline, surface, started_at, elapsed_s, last_status, queued, owned}`) lets the out-of-process terminal CLI read the run. It is written on register/attach/continue and on milestone status lines only (periodic status ticks update memory only), removed when the entry finishes, and every leftover `*/run.json` is removed at boot (`RunRegistry.clear_stale()`, called by `SessionManager` replay). The on-disk `queued` count can lag until the next milestone; in-process callers use `runs.snapshot(id)`. A `run.json` is only trusted while the session's `meta.json` state is busy.
- **Placeholder during routing:** a chat turn registers a task-less entry (`register_pending`) right after the busy check and before `route_async`; `_spawn` attaches the task (`runs.attach`). A `/stop` that lands on the placeholder only records the reason; the turn starter sees it before spawning, writes `[stopped] stopped by user`, moves `routing → failed` (which accepts the next message) and drops the entry. Every early exit (adapter resolve 503, 422, storage failure, Discord dispatch failure) drops the placeholder and (except at shutdown) moves a session left in `routing`/`agent_running` to `failed`; handoff children (`POST /api/handoff`) get the same treatment.
- **Queue, then flush as one follow-up turn (D1):** "busy" is decided by the registry entry (`runs.active(id)`), not by the state alone. A message to a session with an entry is appended to the transcript as a `user` line with `queued: true`, added to the FIFO, and answered with `queued (<n>) — runs when the current agent run finishes · /stop to interrupt` (web: `POST /api/chat` returns `{"queued": true, "position": n, "session_id": …}` and the line arrives as a `[harness]` notice; Discord: posted in the channel). When the run ends, `_settle_run` takes the queue while still busy, moves `relaying → idle` inside `asyncio.shield`, takes anything that queued meanwhile, and — if the session is `idle` — keeps the entry as a continuation (`runs.continue_`) and starts ONE follow-up turn with all queued messages joined by blank lines. Messages arriving during the flush queue onto the continuation. The message is queued before its transcript line is written: if that write fails, it stays queued (it will run) and the web answer adds `"warning": "transcript write failed"` (logged; Discord likewise keeps it queued). If the run did not end `idle`, the queued messages are dropped with `[harness] dropped <n> queued message(s) — the run did not end cleanly`. `runs.finish(id, task)` is identity-checked and always runs in the innermost `finally`.
- **Shutdown never flushes:** a cancel without a stop reason is a shutdown and propagates; queued messages are dropped (logged), never started, also when `app.state.shutting_down` (set by the lifespan on exit) or `DiscordBot._stopping` is set.
- **`/stop` (D2):** `runs.cancel(id, reason="stopped by user")` drops the queue and cancels the asyncio task, then waits up to `CANCEL_TIMEOUT_S` (15 s). Both relay loops iterate the adapter stream inside `contextlib.aclosing(...)`, so the cancel closes the generator and the adapter's process-group kill (`adapters/base.py kill_process_group`) runs before `/stop` answers; a pipeline run is marked `cancelled` by its runner. The run task calls `uncancel()` and writes the final `[stopped] stopped by user` with `meta.stopped = true` (and `failed = true`); the session then settles `idle`. The reply is `stopped the running agent in session <id>`, plus `dropped <n> queued message(s): "…"` (each preview 60 chars). A stopped final is not an error: `/session` history shows `[stopped] …`, Discord shows `⏹️ [stopped] stopped by user`, the web UI a neutral `[stopped]` block.
- **Settling:** the first terminal event (`final`/`failed`) marks the entry `settling` before the final is written; a `/stop` after that cancels nothing and answers `the run in session <id> is already finishing` (exactly one final per run). A task cancelled before its first step is reaped by a done callback that writes the stopped final and settles the session `failed`.
- **Stale-placeholder backstop:** a task-less entry older than `STALE_PENDING_S` (600 s) is presumed orphaned; a `/stop` on it drops the entry instead of only recording the reason. Age is the only signal: if the starter was merely slow and still running, its later `runs.attach` finds no entry, logs a warning and the run proceeds untracked (no Stop, no queue, no `run.json`).
- **Progress (D3):** `/session` on a running session adds `agent running: <agent>[ (pipeline <p>)] for <elapsed>[ · last: <status>][ · <n> queued]` under the `resumed session …` line (`routing…` while no agent is picked yet) and returns it as `data.run`; `/status` appends `session <id>: agent running: …` for the caller's current session. The terminal CLI (D4) has no current session, so only its `/session <id>` shows the run (read from `run.json`); it cannot stop.
- **APIs:** `GET /api/session/{id}` carries `run` (the registry snapshot, else `run.json`, else the `owned: false` stand-in; `null` unless the state is busy). `GET /api/sessions` rows carry `running` (state in `BUSY_STATES`) and `stoppable` (a gateway registry entry exists).
- **Discord (D5):** switching away from a running session is allowed; the running session keeps its `_session_channels` mapping, so its remaining output still lands in the channel where it started. `/new` while the channel's session is busy does not archive it: a fresh session is created explicitly and bound to the new thread (or, without threads, takes the channel over while the running one keeps only its output mapping). When a run ends, its `_session_channels` entry is dropped if the session's meta channel no longer points there.
- **Runs not owned by the gateway (D6):** task-loop and scheduler sessions are resumable and readable (history + state) but have no registry entry. `/stop` answers `this run is owned by the task loop/scheduler — not stoppable from chat`; a message cannot be queued (nobody would flush it): web answers `409 session busy: <state> (run owned by the task loop/scheduler)`, Discord replies the same text plus ` — /new to start a fresh conversation`. With neither a registry entry nor a `run.json`, `GET /api/session/{id}`, `/session` (`data.run`) and `/status` report a read-only stand-in run (`runs.unowned_run_snapshot()`: `{agent, pipeline, surface, started_at, elapsed_s, last_status}` all `null`, `queued: 0`, `owned: false`), rendered as `agent running (task loop/scheduler)` without a duration.
- **Web UI:** the pinned session id is kept in `sessionStorage` (`bob.chatSession`), so the Chat page re-pins and replays it after visiting another page. A run banner above the prompt shows `agent running: <agent> · <elapsed> · last: <status>` (elapsed = the snapshot's `elapsed_s` plus local monotonic time since it arrived) with a **Stop** button (confirmation dialog, sends `/stop`); a task-loop/scheduler run (`owned: false`) shows a read-only `agent running (task loop/scheduler)` without Stop or elapsed time. While the session is busy or has a run, the page polls `GET /api/session/<id>?tail=1` every 15 s (`RUN_POLL_MS`), immediately when no snapshot is known and after a stream reconnect, so runs started elsewhere and lost finals never leave the banner stuck. The sessions panel badges running rows (`running`). Request errors show the server's `detail`.
- **Known limitation (pre-existing):** the scheduler routes a session's turn without a registry entry, so a chat message that lands while the scheduler is routing that session (before it is visibly busy) passes the busy check and can start a second turn on the same session. Not fixed; the window is small and only affects sessions the scheduler targets.

### Web dashboard (task 28)

The gateway UI is a React single-page dashboard. It replaced the htmx page (`gateway/ui.py`, `login_page.py`, `theme.py`, `static/htmx.min.js` were removed), and the API now answers JSON only (no `hx-request` fragments).

- **Stack:** React 19, TypeScript, Vite 8, Tailwind CSS 4, shadcn/ui (Radix base, `nova` preset; components copied into `web/src/components/ui/`), lucide icons, react-router (library mode, `BrowserRouter`). Tests: Vitest + Testing Library + jsdom (`web/src/**/*.test.ts(x)`), pytest for the endpoints and SPA serving, Playwright-Python e2e (`src/bob-harness/tests/ui_browser/`) against a real uvicorn gateway with the image's Chromium.
- **Source and build:** source in `src/bob-harness/web/`. `vite build` writes to `src/bob-harness/bob_harness/gateway/static/app/` (gitignored, never committed). The image builds it in a `node:24.23.0-alpine` stage (`FROM … AS web` in `dockerfiles/Dockerfile.hermes`) and copies only the built static files into the runtime image (no UI `node_modules` there). For development, `scripts/web.sh install|build|test|shell` runs the same Node image in Docker (node_modules in the named volume `bob-web-node-modules`), so the host needs no Node.
- **Layout:** a collapsible left sidebar (expanded = icon + name, collapsed = icons only) with Home / Chat / Tasks / Jobs / Skills, a small system box, the theme selector, the user row with **Log out**, and the version. The header shows the page title and the sidebar toggle. The Chat page adds a collapsible sessions panel on the right. Both collapse states are layout preferences kept in `localStorage` (`bob.sidebar`, `bob.sessionsPanel`). They are not security relevant.
- **Pages:**
  - **Home:** status, counts (sessions, tasks, jobs, skills), agents, router counters for today, system usage (from `GET /api/overview`, polled every 10 s). Shows "n/a" for jobs when no scheduler is wired.
  - **Chat:** a web CLI. A monospace terminal log, a welcome banner (agents, skills count, commands), the status line `● ready │ session <id> (<state>) │ stream: live │ N sessions` and a `❯` prompt. Typed blocks keep the task 24-26 tags and order rules (`[you]`, `[routed to X]`, `[response]`, `[info]`, `[tool]`, `[status]`, `[harness]`, `[error]`, a transient streaming block, "routed by fallback rules", "(empty reply)"). The rendering rules live in a pure reducer (`web/src/chat/chatReducer.ts`). Sessions panel: **New chat** (sends `/new`), refresh, rows (title, relative time, state, polled every 5 s). Clicking a row asks *Continue session ‹title›?*; **Continue** sends `/session "<id>"`.
  - **Tasks:** table (id, state, title, depth/parent, updated) with a state filter, polled every 5 s. A row opens a detail sheet (`GET /api/task/{id}`). A `WAITING_INPUT` task has an answer form (`POST /api/tasks/answer/{id}`).
  - **Jobs:** table (id, kind, schedule type, created) from `GET /api/schedule`. A row opens a detail sheet (`GET /api/schedule/{id}`). Creating and deleting jobs is not in the UI (the API routes exist).
  - **Skills:** search box and a card grid (name, slug, description) from `GET /api/skills`.
- **Routes and auth:** the gateway serves the same `index.html` (`Cache-Control: no-store`) for `/`, `/chat`, `/tasks`, `/jobs` and `/skills` (`gateway/spa.py`). These are login-gated: without a session cookie or `X-API-Key` they answer `303 → /login`. `/login` is public (an authenticated caller gets `303 → /`). The hashed bundle under `/assets/*` is public with `Cache-Control: public, max-age=31536000, immutable`. The bundle is looked up per request, so a rebuild needs no restart. When it is missing, a page route answers **`503 web UI not built — run scripts/web.sh build`**. The login API is unchanged (`POST /api/login`, `POST /api/logout`). In the browser, any API `401` sends the user to `/login`.
- **Chat wiring:** each typed line goes to `POST /api/chat` (JSON). Harness commands (`/help`, `/status`, `/new`, `/session "<id>"`, …) are answered by the command layer in that response. Agent turns stream over one `EventSource` per pinned session (`GET /api/chat/stream?session_id=<id>`). A `/session` switch clears the log and replays `GET /api/session/<id>?tail=500`.
- **Read-only APIs added for the dashboard** (all need a login or `X-API-Key`, except `/api/login/status`):
  - `GET /api/login/status` (public) → `{"configured": bool}`, whether `BOB_HARNESS_UI_PASSWORD` is set. No other fields. The login page disables the form and shows "Web UI login is not configured — set BOB_HARNESS_UI_PASSWORD" when it is `false`.
  - `GET /api/overview` → `{version, uptime_s, status, user, sessions: {total, by_state, active}, tasks: {total, by_state}, jobs: {total, by_kind} | null, skills: {count, names[≤12]}, agents: [{name, enabled, default_model, default_profile | default_agent, profiles?}], router: {calls_today, fallback_today, model}, system: {load, cpus, memory, process_rss, disk}}` (`gateway/overview.py`). It contains names, counts and non-secret settings only: no binary paths, keys, router `base_url` or password. `user` is the configured UI username. System readings avoid psutil: `os.getloadavg`, cgroup v2 `memory.current`/`memory.max` (or `/proc/meminfo`), `/proc/self/status` VmRSS, and `shutil.disk_usage(storage.data_dir)`. Each reading is `null` when unreadable.
  - `GET /api/skills` → `{"skills": [{slug, name, description}], "count": n}` (`SkillsEngine.list_skills()`, read-only, never rewrites `INDEX.md`).
  - `GET /api/schedule/{job_id}` → `{id, kind, created_ts, schedule: {type, expr | seconds | at}, next_run, payload, runs: [{ts, outcome}] (last 10)}` (`SchedulerEngine.job_detail()`). 404 for an unknown id, 503 when the scheduler is not wired. It uses the generic id guard, so config-seeded ids such as `daily-report` work.
- **Job exposure rule:** the job **list** (`GET /api/schedule`) stays the minimal R11 projection: `{id, kind, created_ts, schedule.type}`, with no expressions, payloads or trigger internals. The per-job **detail** route deliberately shows more, because cron expressions are not secrets and the route requires login: the schedule expression (`expr` / `seconds` / `at`), the next run time, the last 10 ledger runs (only `{ts, outcome}`, never `detail` or `channel`) and a payload summary. The summary is: `spawn_agent` = agent + prompt (first 300 chars); `drop_task` = description (first 300 chars); `run_script` = the script's basename + argument count + timeout. Script arguments are never shown, because they could carry secrets.
- **Theme contract (unchanged from task 27):** cookie `bob_harness_theme` = `system` (default) / `light` / `dark`, 1 year, `Path=/`, SameSite=Lax, `Secure` only on https, not HttpOnly. The inline head script lives in `web/src/lib/themeHeadScript.ts` and is spliced into `index.html` at build time. It also re-reads the cookie on `pageshow`. Palette: neutral grays (dark = the task-27 dark grays, light = white/zinc). Colour is used only for meaning: green = running/done, amber = waiting, red = error.
- **Safety:** React renders all agent and session text as text. A Vitest test fails if `dangerouslySetInnerHTML` appears anywhere in `web/src`.

### Services

| Service | Description | Port |
|---------|-------------|------|
| `ollama` | LLM inference engine (local and cloud models) | 11434 |
| `agent` | Single container: the Python harness (gateway/UI :8181, router, Discord bot, task loop, scheduler) delegating to the Hermes profiles (`researcher`, `simple`) and OpenCode | 8181 (bob-harness gateway, loopback) |
| `searxng` | Privacy-respecting metasearch engine | 8888 |
| `valkey` | Redis-compatible cache for SearXNG | 6379 |

### Service Dependencies

- `agent` depends on `ollama` (LLM inference, healthy) and `searxng` (started)
- `searxng` depends on `valkey` (caching)

The compose `agent` healthcheck is a TCP check on port 8181 (`start_period: 120s`). The harness gateway answers `{"ok":true}` on `/healthz` and serves the UI at `/` (unauthenticated browsers are redirected to `/login`; the API key header still works for scripts) (task 22: bootstrap execs `python -m bob_harness.supervisor` directly — no supervisord layer; the legacy per-profile Hermes gateway is held down by the `02-bob-harness-only` cont-init hook so the harness bot owns the Discord identity).

### Agent Profiles

The orchestrator is the **Python harness** (`/app/bob-harness`, gateway/UI + router + Discord bot + task loop + scheduler) — there is no `main` profile. The Hermes profiles are one-shot workers the harness invokes:

| Profile | Model (default) | Role |
|-------|-------|------|
| `researcher` | `glm-5.3:cloud` (cloud, via Ollama) | Research specialist — performs deep research, analysis, cross-referencing of sources |
| `simple` | `glm-5.3-flash:cloud` (cloud, via Ollama) | Simple task handler — web search, summaries, data extraction, S3 uploads; the `agents.hermes.default_profile` chat fallback |

Model defaults live in `src/config/hermes.template.yaml`; per-profile overrides (e.g. the per-request `ollama_num_ctx` context pins) are set in `src/agents/{name}/hermes.partial.yml` (see [Configuration Guide](./CONFIGURATION.md)). GLM cloud limits: 512000-token context, 32000-token output.

Coding tasks are handled by **OpenCode CLI** (its own agent, not a Hermes profile — task 22 removed the coder profile): OpenCode CLI is installed at image build time (`npm install -g opencode-ai@1.18.32`, a deliberate pin — not `@latest`) and invoked by the bob-harness as `opencode run <prompt> --format json` inside a validated workdir under `/app/projects`. Its agent models (`src/config/opencode.template.jsonc` → `opencode.jsonc`): `build` primary = `glm-5.3-flash:cloud`, `plan` primary = `glm-5.3:cloud`, `code-reviewer` primary = `kimi-k2.7-code:cloud` (read-only: write/edit tools disabled); its subagents (`general`, `explore`, `scout`) use `glm-5.3-flash:cloud`.

### OpenCode: Coding Engine

```
┌─────────────────────────────────────────────────────────────────┐
│                OpenCode CLI (in the agent container)            │
│                                                                 │
│  - Invoked per run by the bob-harness opencode adapter:             │
│    `opencode run <prompt> --format json` (NDJSON event stream)  │
│  - workdir is mandatory and must be nested under /app/projects  │
│    (task workdir, or /app/projects/bob-harness-sessions/<session>)  │
│  - Configured via opencode.jsonc (env-substituted template)     │
│                                                                 │
│  Volumes:                                                       │
│  - /app/projects     <- shared git repos and code              │
│  - /app/results      <- task output files                      │
└─────────────────────────────────────────────────────────────────┘
```

## Configuration Flow

The container runs s6 as PID 1 and uses `/app/scripts/bootstrap.sh` as the container command; the script provisions the two Hermes profiles (`researcher`, `simple`), seeds the harness state, and then execs the harness long-runner directly (task 22: `python -m bob_harness.supervisor` — no supervisord layer; the legacy hermes gateway never auto-runs, see the `02-bob-harness-only` cont-init hook):

```
┌──────────────────────────────────────────────────────────────┐
│                    Container Startup Flow                      │
│                                                               │
│  bootstrap.sh (container CMD /app/scripts/bootstrap.sh)       │
│     │                                                         │
│     ├── 2. Hermes profiles (researcher, simple)               │
│     │   Each under /opt/data/hermes/profiles/{name}/:                │
│     │   ├── config.yaml missing? → generate-config.sh         │
│     │   │   (merge hermes.template.yaml + the profile partial │
│     │   │    via merge-yaml.mjs, partial wins)                │
│     │   ├── config.yaml exists? → reconcile with the current  │
│     │   │   partial (one-time .pre-reconcile.bak snapshot)    │
│     │   └── SOUL.md, skills, profile.yaml, per-profile .env   │
│     │   Each under /opt/data/hermes/profiles/{name}/:                │
│     │   ├── config.yaml (generate or reconcile, as above)     │
│     │   ├── SOUL.md, skills/, profile.yaml bot roster         │
│     │   │   (ui_meta.hermes-bots), per-profile .env           │
│     │   │   (umask 077 then chmod 600)                        │
│     │   └── Bot Chat session (message_agent path; best-effort)│
│     │                                                         │
│     ├── 3. OpenCode CLI config (written unconditionally)      │
│     │   └── env-substitute opencode.template.jsonc →          │
│     │       /opt/data/opencode/opencode.jsonc         │
│     │                                                         │
│     ├── 4. bob-harness state root (+ skills seed)                 │
│     │   └── /opt/data/bob-harness (config from template once,     │
│     │       memory seed, skills)                              │
│     ├── 5. Default Ollama model                               │
│     │   └── Pull the template default glm-5.3-flash:cloud if  │
│     │       missing (best-effort, capped at 30 minutes); a    │
│     │       cloud manifest pull, not a large local download   │
│     │                                                         │
│     └── 5. exec python -m bob_harness.supervisor                  │
│          (the gateway/UI fronts the bob-harness; container        │
│           lifetime equals the bob-harness process)                │
└──────────────────────────────────────────────────────────────┘
```

Bootstrap is idempotent — a container restart re-runs provisioning safely before exec-ing bob-harness again.

The harness config seeded in step 4 is pointed at via the compose env `BOB_HARNESS_CONFIG: /opt/data/bob-harness/config.yaml`. Without it `load_config()` looks for `./config.yaml` in the CWD (`/app`), finds none, and **silently falls back to built-in defaults** — every YAML-only setting (`logfire.enabled`, `rate_limit`, scheduler jobs) is discarded while flat `BOB_HARNESS_*` env overrides still apply. Regression fixed in commit `ec2dd44`; `tests/harness-contracts.test.ts` asserts the seven `BOB_HARNESS_*` keys compose exposes, `BOB_HARNESS_CONFIG` included. See [Configuration Guide](./CONFIGURATION.md) for the file/precedence description and the [Observability (Logfire)](./CONFIGURATION.md#observability-logfire) section.

### Key Files

| File | Purpose |
|------|---------|
| `src/config/hermes.template.yaml` | Shared Hermes config template (model defaults, toolsets, agent settings; sets `gateway.multiplex_profiles: true`, which applies globally to the single gateway) |
| `src/agents/{name}/hermes.partial.yml` | Per-profile config overrides (e.g. per-request Ollama context via `ollama_num_ctx`) |
| `src/agents/{name}/SOUL.md` | Agent personality and behavioral instructions |
| `src/config/opencode.template.jsonc` | OpenCode CLI config template (env-substituted at startup) |
| `src/bob-harness/bob-harness.template.yaml` | Harness config template (server bind, `logfire`, `rate_limit`, `router`, `agents.hermes.default_profile`); seeded once to `/opt/data/bob-harness/config.yaml` by bootstrap, pointed at via `BOB_HARNESS_CONFIG` |
| `src/bob-harness/web/` | React web dashboard source (built into `bob_harness/gateway/static/app/` by the Dockerfile `web` stage or `scripts/web.sh build`; see [Web dashboard](#web-dashboard-task-28)) |
| `src/scripts/bootstrap.sh` | Container command: provisions profiles + harness state, then execs `python -m bob_harness.supervisor` |
| `src/scripts/generate-config.sh` | Config generation orchestrator |
| `src/scripts/merge-yaml.mjs` | YAML deep-merge utility (partial wins on overlapping keys) |
| `src/scripts/migrate-volumes.sh` | One-time migration of old per-agent volumes into `./volumes/agent` |
| `src/config/searxng.settings.yml` | SearXNG configuration |

## Skills Architecture

Skills live in standalone directories under `/app/skills/<name>/`, each carrying its own `SKILL.md` (interface documentation), its implementation, and its own dependency manifest (`package.json`; TypeScript skills are invoked via a per-skill `cli.ts`). Invocation is direct, following each `SKILL.md`: `node /app/skills/<name>/cli.ts '<json>'` for TypeScript skills and `python3` for the searxng-web-search helper script. There is no central runner and no tsc build — `/app/skills` has no `dist/`; per-skill runtime dependencies are installed at image build time.

```
src/skills/
├── index.ts                    # Skill registry (tests/jest use; runtime invokes skills directly)
├── delegate-profile/           # In-process profile delegation
│   ├── SKILL.md
│   ├── cli.ts                  # node /app/skills/delegate-profile/cli.ts '<json>'
│   ├── package.json
│   └── index.ts
├── searxng-web-search/         # Python: stdlib-only, no dependency manifest
│   ├── SKILL.md
│   └── scripts/
│       └── searxng_search.py   # python3 /app/skills/searxng-web-search/scripts/searxng_search.py
├── grok-search/
│   ├── SKILL.md
│   ├── cli.ts
│   ├── package.json
│   └── index.ts
├── x-com/
│   ├── SKILL.md
│   ├── cli.ts
│   ├── package.json
│   └── index.ts
├── aws-s3/
│   ├── SKILL.md
│   ├── cli.ts
│   ├── package.json
│   ├── package-lock.json       # committed; Dockerfile `npm ci` uses it
│   └── index.ts
├── data-extraction/
│   ├── SKILL.md
│   ├── cli.ts
│   ├── package.json
│   └── index.ts
└── math-operations/
    ├── SKILL.md
    ├── cli.ts
    ├── package.json
    └── index.ts
```

Skills ship with their manifests: `src/skills/` is copied as-is to `/app/skills` during the Docker build and per-skill runtime dependencies are installed right there (aws-s3 is currently the only skill with runtime dependencies — installed via a per-skill `npm ci` with a BuildKit npm cache mount; the stdlib-only skills need nothing). There is no compilation step — the image's Node runs the skills' `.ts` files natively via type stripping. At container startup `bootstrap.sh` resets and copies each skill directory into `/opt/data/skills/` and every profile's `skills/` directory (skipping `node_modules`) so the Hermes agent's skills system lists them; runtime invocation follows each SKILL.md.

### Skill Integration Status

| Skill | Status | Description |
|-------|--------|-------------|
| searxng-web-search | ✅ Active | Web search via local SearXNG instance (free, no API keys) |
| grok-search | ✅ Active | X.com search via xAI Grok's x_search tool (fallback for x-com) |
| x-com | ✅ Active | Direct X.com (Twitter) API access for posts, users, timelines |
| aws-s3 | ✅ Active | Upload files and generate presigned URLs for S3 |
| data-extraction | ✅ Implemented | Extract structured data from websites/documents |
| math-operations | ✅ Implemented | Mathematical calculations and operations |
| delegate-profile | ✅ Active | In-process task delegation to the researcher/simple profiles |

Skills are invoked directly (see each SKILL.md for flags and parameters):
```bash
node /app/skills/<skill-name>/cli.ts '<json-params>'
```
(`python3` for the searxng-web-search helper script — `python3 /app/skills/searxng-web-search/scripts/searxng_search.py`.)

## Data Flow

```
+----------------------------------------------------------------------+
|                           Data Flow                                  |
|                                                                      |
|  User -> Discord bot / gateway UI (:8181)                            |
|                        |                                             |
|                        v                                             |
|   Router brain (pydantic-AI LLM): agent + profile | opencode         |
|                        |                                              |
|           +------------+--------------+                              |
|           v                           v                              |
|      hermes adapter            opencode adapter                      |
|      hermes -p <profile>       opencode run --format json            |
|      chat --oneshot            (validated workdir under              |
|                                 /app/projects)                       |
|           |                           |                              |
|           v                           v                              |
|   +-----------------------------------------------------+           |
|   |   /opt/data/ (agent workspace; task 23 folder split)  |           |
|   |   - bob-harness/  (bob-harness state: config.yaml,    |           |
|   |     sessions, tasks, memory, skills, ledger,          |           |
|   |     scheduler state, logs)                            |           |
|   |   - hermes/       (hermes agent state: HERMES_HOME,   |           |
|   |     profiles/{researcher,simple}/, memories)          |           |
|   |   - opencode/     (opencode config + XDG state)       |           |
|   +-----------------------------------------------------+           |
|                        |                                             |
|                        v                                             |
|                 tasks/<id>/result.md +                                |
|                 ./volumes/results/                                    |
|              (final output to user)                                  |
|                                                                      |
|   +----------------------------------------------------------+      |
|   |                    External Services                      |     |
|   |   SearXNG (:8888) | X.com API | xAI Grok | AWS S3         |     |
|   +----------------------------------------------------------+      |
+----------------------------------------------------------------------+
```

### Agent Run Protocol

The bob-harness decides agent + profile per turn/task via `RouterBrain.route_async`/`analyze_async` (pydantic-AI LLM call; keyword fallback when the provider is down; NEVER raises for provider problems — F4/F5):

1. The chat turn / Discord message / inbox task / scheduled job is routed to `hermes` or `opencode`
2. A `RunSpec` is built: hermes always carries `-p <profile>` (LLM-picked `simple`/`researcher`; config default `agents.hermes.default_profile` when the route omits it), opencode carries a validated workdir under `/app/projects`
3. The adapter streams the child's stdout into the session transcript (chunks, tool events, exactly one terminal `final`/`failed`); a pipeline turn (chat/Discord only) runs one adapter run per phase instead and ends with one summary `final`/`failed` (see [Multi-phase pipelines](#multi-phase-pipelines))
4. Task results are written to `tasks/<id>/result.md`; the FSM moves the task to DONE/FAILED; `/app/results` remains the payload drop


### Storage Locations

| Path (Container) | Path (Host) | Purpose |
|-------------------|-------------|---------|
| `/opt/data/bob-harness` | `./volumes/agent/bob-harness/...` | bob-harness state root: config.yaml, sessions, tasks, memory, skills, logs, runs ledger, scheduler state |
| `/opt/data/hermes` (`HERMES_HOME`) | `./volumes/agent/hermes/...` | Hermes agent state: profiles/, memories/ |
| `/opt/data/hermes/profiles/{researcher,simple}` | `./volumes/agent/hermes/profiles/...` | Profile workspaces (config, SOUL.md, skills, per-profile `.env`) |
| `/opt/data/opencode` | `./volumes/agent/opencode/...` | OpenCode config (opencode.jsonc) + XDG state (`config/`, `data/`, `state/`, `cache/`) |
| `/app/results` | `./volumes/results` | Agents results data (research pipelines: `<YYYY-MM-DD>/<session-id>/`) |
| `/app/projects` | `./volumes/projects` | Shared project workspace (git repos, code) |
| `/root/.ollama` | `ollama_data` volume | Downloaded models |
| `/etc/searxng` | `searxng_config` volume | SearXNG configuration |
| `/var/cache/searxng` | `searxng_data` volume | SearXNG cache |
| `/data` | `valkey_data` volume | Valkey/Redis data |

## Multi-phase pipelines

Long-running chat/Discord requests run as a deterministic chain of agent runs (`bob_harness/pipelines/`) instead of one adapter run. `PipelineRunner` satisfies the `AgentRun` protocol, so both relay loops consume it like an adapter; the shared turn logic lives in `gateway/pipeline_dispatch.py`. Inbox tasks and scheduled jobs never run pipelines.

### Detection and follow-ups

- **Router field:** `Route.pipeline` (`"coding" | "research" | null`) is filled by the router LLM, then `_finalize_route` applies the deterministic `detect_pipeline(text)`: coding = ("implementation plan" or "plan first") + ("code review" or "project"); research = "research" + (report/analysis/analyze) + (save/`.md`/"md file"). The detector beats the LLM; an LLM-only pipeline value is accepted only for requests of ≥200 characters. A pipeline route is forced onto its agent (`opencode`, or `hermes` with profile `researcher` unless set). Scheduled jobs and handoff children (which never run pipelines) route with `finalize_pipeline=False`: no detection, the LLM's agent/profile stand and the route carries no pipeline.
- **Coding follow-up** (`pipeline_for`): in a session that already ran a coding pipeline, a later turn runs the coding pipeline again when `is_change_request(text)` (some clause starts, after politeness words, with a change verb — add/make/change/fix/… — AND names a code artifact — button/page/theme/dark mode/endpoint/…, with no inquiry word such as summary/status/report/explain in that clause; questions never qualify), or when the router picked `opencode`, the text is at least 60 characters and `is_inquiry(text)` is false (a short "thanks, looks good" stays a single run). Otherwise the turn is a normal single run.
- **Follow-up runs** (coding: `follow_up` = the session has a *plan-complete run*, i.e. a coding run whose `plan` phase is `done` — `last_plan_suffix`; a run that failed at plan, was interrupted or cancelled before plan finished does not count; research: the session already has a research run) skip `review_plan` (user decision), number their artifacts `-2`, `-3`, … (by run number) and resume the session's opencode session (`agents_refs["opencode"]`). The plan prompt references the LAST plan-complete run's plan (`docs/PLAN{-n}.md`), passed to the runner as `prev_plan_suffix` (not run number − 1, which may be a research run).
- `pipelines.enabled: false` turns everything back into single runs.

### Phases

| Pipeline | Phase | Agent / role | Output | Validator |
|---|---|---|---|---|
| coding | `plan` | opencode `--agent plan` | `docs/PLAN{-n}.md` | ≥200 chars |
| coding | `review_plan` | opencode `--agent code-reviewer` | `docs/PLAN_REVIEW{-n}.md` | non-empty; skipped on follow-ups |
| coding | `implement` | opencode `--agent build` | project files | some project file changed during the attempt |
| coding | `review_code` | opencode `--agent code-reviewer` | `docs/CODE_REVIEW{-n}.md` | non-empty |
| coding | `fix` | opencode `--agent build` | project files | non-empty; skipped when the review ends with `NO_ISSUES` |
| research | `gather_news` | hermes `-p simple` | `materials-news.md` | file written by this attempt, ≥500 B |
| research | `gather_markets` | hermes `-p simple` | `materials-markets.md` | file written by this attempt, ≥500 B |
| research | `analyze` | hermes `-p researcher` | `report.md` | file written by this attempt, ≥1500 B |

- Coding runs in the session workdir `/app/projects/bob-harness-sessions/<SID>`; all phases share ONE opencode session (`--session`). The harness writes the review/plan artifacts itself from the phase's final text.
- Research writes to `<results_root>/<local date>/<SID>/` (default `/app/results/...`); the prompts confine helper scripts / raw data to its `work/` subdir and forbid the gather phases from analysing or writing a report. Each hermes phase starts a fresh session.
- The final reply is a summary (phases with status/duration/attempts, artifact paths, tail of the last phase output).

### Persistence

| File | Content |
|---|---|
| `sessions/<SID>/pipeline.json` | session `kind` (first run's), `workdir`, `results_dir`, `runs[]` (`run`, `kind`, `request`, `follow_up`, `status` = running/done/failed/cancelled/interrupted — a run left `running` by a restart is rewritten to `interrupted` by the boot replay when it marks the session `agent_failed` (atomic rewrite; the next pipeline run of the session also marks any leftover `running` run), `phases[]` with name/agent/role/status/attempts/duration_s/session_ref/artifact/error/reason) |
| `sessions/<SID>/pipeline/run<n>-<phase>.md` | each phase's final text |
| `state/pipelines.jsonl` | one row per phase outcome (`done` / `skipped` / `retrying` / `failed`) |
| `runs_ledger.jsonl` | one row per adapter run (each phase attempt), incl. `cancelled by harness: stall` |
| `logs/bob-harness.log` | root harness log mirrored to the volume (rotating, 10 MB × 5; `supervisor.attach_file_log`) |

(paths relative to `/opt/data/bob-harness`)

### Status relay

The runner emits `system` events whose `.text` starts with `[status] `; `relay_status` publishes each as a `reply.chunk` with `source:"status"` and logs it. **Milestones** (pipeline started, phase started/finished/skipped, `stepping in: …`) are also persisted as `system` transcript notes; **periodic ticks** (`[status] <phase>: running 5m00s, last activity: <tool> (Ns ago)`, every `status_interval_s`) go to SSE/bus and the harness log only. The web chat renders `[status]` lines; the Discord placeholder message shows the latest milestone.

### Stall watchdog and step-in

- Every phase stream runs through `supervise_stream`: liveness = any adapter event OR a change of the phase probe. After `stall_timeout_s` without either, the stream is cancelled exactly once with reason `stall`; the adapter's own `finally` reaps the process group (SIGTERM → grace → SIGKILL, also for SIGSTOP-ed children) and ledgers `cancelled by harness: stall`; the phase attempt then fails with `stalled: no agent activity for Ns (watchdog)`.
- **Probes:** hermes prints nothing until the end, so hermes phases probe the profile dir + `logs/` + `sessions/` mtimes (`mtime_probe`); opencode phases probe the workdir (`tree_probe`: bounded walk, file mtimes only, host OS junk such as `.DS_Store` / `._*` ignored, pruned dirs like `node_modules` / dot-dirs counted by their own dir mtime but never descended).
- **Retry** (`phase_retries`, default 1 → 2 attempts): stalls, adapter failures and validator rejections retry the phase with `Previous attempt problem: <reason>. Fix it.` appended. opencode resumes the phase's own session — its ref comes from the adapter's early `started` event (first `sessionID`), so it is known even when the run is killed; hermes retries resume the session the failed attempt reported or, when killed before `final`, the newest session recovered from the profile store. An inherited opencode ref (from an earlier run) that fails within 30 s with no output is treated as stale and dropped (retry without `--session`).
- Phases exhausting their attempts fail the run (`failed` final event naming phase and reason).

### Output hygiene

- `clean_agent_text` strips leaked `<think>…</think>` reasoning (and anything before a dangling `</think>`) before validation, artifacts and `NO_ISSUES` detection.
- The opencode adapter keeps text parts separate (blank-line joined) and sets `final_answer` = text parts after the last tool call of the last assistant message; pipelines prefer it over the whole narrated `final_text` for artifacts and `NO_ISSUES`.

### Session refs and states

- `agents_refs` keys are `opencode` and `hermes:<profile>` (`agent_ref_key`); a legacy bare `hermes` ref is used once for the default profile until the new key is recorded. Pipelines record per-phase refs via `record_ref`, also on failed attempts.
- `ACCEPTS_USER_MESSAGE` (`created`, `idle`, `failed`, `agent_failed`, `routing`) is the shared web + Discord gate: a restart-interrupted `agent_failed` session takes a new message (`agent_failed → routing`) and can be switched to with `/session` on both surfaces.
- Hermes profiles get `SEARXNG_URL` (bootstrap alias of `SEARXNG_BASE_URL`) so the hermes `searxng` web-search provider works.

### Fixes found in live runs (F1–F5)

- F1: the task inbox queue dir is skipped by `list_tasks` (no per-poll "not a task" warning).
- F2: the watchdog tree probe ignores host OS junk and plain dir mtimes (Finder on a bind mount no longer resets the stall timer).
- F3: research prompts confine scratch to `work/` and scope the gather phases (no early report).
- F4: leaked inline reasoning is stripped from phase final text.
- F5: opencode text parts are separated and the final answer is isolated for phase output.

Operational note: the container sets `NODE_ENV=production`, so `npm install` inside it omits devDependencies (e.g. Vite for a generated frontend) unless run with `--include=dev`.

## Environment Variables

See `.env.template` for all configurable variables:

| Variable | Required | Description |
|----------|----------|-------------|
| `OLLAMA_BASE_URL` | No | Ollama API endpoint (defaults to http://ollama:11434) |
| `DISCORD_BOT_TOKEN` | For Discord | Bot token from Discord Developer Portal |
| `SEARXNG_BASE_URL` | No | SearXNG URL (defaults to http://searxng:8888) |
| `USER_X_COM_API_TOKEN` | For X.com | X.com API token for x-com skill |
| `USER_XAI_SEARCH_API_KEY` | For Grok | xAI API key for grok-search skill |
| `USER_AWS_S3_ACCESS_KEY_ID` | For AWS S3 | AWS access key |
| `USER_AWS_S3_SECRET_ACCESS_KEY` | For AWS S3 | AWS secret key |
| `USER_AWS_S3_BUCKET` | For AWS S3 | S3 bucket name |
| `USER_AWS_S3_REGION` | For AWS S3 | S3 bucket region |
| `OLLAMA_CONTEXT_LENGTH` | No | Ollama server context length (compose default: 65536). Known tension: `hermes.partial.yml` pins `ollama_num_ctx` to 256000 for researcher (65536 for simple), which can exceed this default |
| `HERMES_API_TIMEOUT` | No | Hermes API read timeout in seconds (default: 3600) |
| `HERMES_UID` / `HERMES_GID` | No | Linux hosts: run the container with these UID/GID so `./volumes/*` bind mounts are owned by your user |
| `LOG_LEVEL` | No | Logging level (info, debug, warn, error) |
| `LOGFIRE_TOKEN` | No | Logfire ingest token — remote export token for the harness's built-in Logfire instrumentation (pydantic-AI router/analyze agent spans, httpx, system metrics; service name `bob-harness`). Gated by `logfire.enabled` in the harness YAML (template default `true`); unset = no remote export |

<!-- append-anchor: P9 pydantic-ai v2 architecture -->

## Pydantic AI v2 Architecture

The branch `custom-harness-poc` migrates the bob-harness from the pydantic-ai 1.x
API to **pydantic-ai 2.73.0** with the harness capability stack
(**pydantic-ai-harness[coder]==0.73.0**), implemented across phases P0-P8 of
`docs/plans/10-pydantic-ai-v2-migration-plan.md` (task 10). This section renders
the decisions and the capability manifest from that plan (§2, §3.2); the plan doc
is binding and carries the full rationale.

### Dependency pins (requirements.lock, frozen at P0)

| Package | Pin | Role |
|---|---|---|
| `pydantic-ai` | `pydantic-ai==2.73.0` | Router brain + executor agent framework (v2 `Agent` API) |
| `pydantic-ai-slim` | `pydantic-ai-slim==2.73.0` | Core slim distribution (transitive, frozen) |
| `pydantic-graph` | `pydantic-graph==2.73.0` | v2 graph runtime (transitive, frozen) |
| `pydantic-evals` | `pydantic-evals==2.73.0` | v2 evals distribution (transitive, frozen) |
| `pydantic-ai-harness` | `pydantic-ai-harness[coder]==0.73.0` | Capability stack (Memory/Skills/AskUser) + FileMemoryStore + harness Skills loader |
| `json-repair` | `json-repair==0.64.9` | Hard import requirement of the harness package (`[coder]` extra keeps it installed) |
| `pydantic` | `pydantic==2.14.4` | Settings + structured outputs for both agents |
| `pydantic-core` | `pydantic-core==2.50.5` | pydantic runtime (transitive, frozen) |

Banner hygiene: every v2 import path sets `PYDANTIC_AI_NO_BANNER=1` (Dockerfile
ENV + compose env + `tests/conftest.py`) so supervisor logs and smoke output
stay identical in shape.

### Design decisions D1-D7

One-line rationale per decision (full text incl. rejected alternatives: plan §2):

- **D1 — Delegation via a custom capability (toolset), NOT SubAgents entries**
  — hermes/opencode stay real subprocess adapters speaking their native CLI
  protocols (argv snapshots, `--resume`/`--session`, child-env allowlist); a
  custom `delegate_run` capability exposes them as tools without faking the
  in-process `AbstractAgent` message graph that harness `SubAgents` entries
  would require.
- **D2 — `executor` adapter in the existing registry; taskloop remains sole
  invoker** — the v2 pydantic agent is wrapped as an `AgentRun` adapter
  registered alongside `hermes`/`opencode`; taskloop stays the single task
  runner and every consumer keeps the closed `StreamEvent` contract
  (`started/chunk/final/tool/failed/system`). Delegation inside executor runs
  is nested, never task-origin; SUBTASK_DROP remains a taskloop/FSM-side event.
- **D3 — WAITING_INPUT gate on deferred tool calls; persisted resume seed**
  — the executor's ask tool raises `CallDeferred` (AskUser capability), the run
  returns `DeferredToolRequests`, and TaskLoop parks the task exactly as today
  (FSM `RUNNING -> WAITING_INPUT`, `gates.jsonl`, 24h timer) while additionally
  persisting `run.all_messages_json()` + a `DeferredToolResults` seed into the
  task folder; `answer()` resumes the SAME run — parked questions survive
  restarts. Subprocess adapters keep the prompt-append resume untouched.
- **D4 — One shared memory store; plain-file format + budgets preserved** —
  `MemoryEngine` is reimplemented over
  `FileMemoryStore(<storage.data_dir>/memory, workspace=LocalWorkspaceBackend)`,
  the same store the executor's `Memory` capability binds: plain
  `MEMORY.md`/`USER.md`/`lessons.md` files with the existing char budgets, plus
  the read-observe-then-write SHA-256 content versions and audit ledger the SDK
  store provides.
- **D5 — Harness `Skills` capability on existing folders; SkillsEngine keeps
  INDEX.md** — the `Skills` capability mounts the existing
  `<data_dir>/skills/*/SKILL.md` folders (`missing_directories='skip'` on a
  fresh tree) while `SkillsEngine` stays the sole owner of the
  byte-deterministic `INDEX.md` and the SKILL_DRAFT capture flow.
- **D6 — Harness coder capabilities NOT adopted** — `Coder`, `FileSystem`,
  `Shell`, `DockerContainer` (and `ModelRouter`) are not mounted on any agent;
  OpenCode remains the coder via delegation (D1). The only workspace machinery
  adopted is `LocalWorkspaceBackend` (memory/skills store bindings). The
  `[coder]` extra stays installed because the package hard-requires
  `json-repair` at import time.
- **D7 — Router stays capability-free** — `RouterBrain` keeps pure
  temperature-0 schema calls with one retry and the keyword fallback as the
  decision floor; capabilities would inject instructions/toolsets that break
  the `_PROMPT_CHAR_CAP` budget and add a failure mode to the never-blocking
  contract. The router consumes pre-capped projections (`digest()` ≤ 600
  chars, index ≤ 1500 chars) and never touches the memory/skills stores
  directly.

### Capability manifest — executor agent

| Capability | Mount / data binding | Config keys | Notes |
|---|---|---|---|
| `Memory` | `Memory(store=FileMemoryStore(<storage.data_dir>/memory, workspace=LocalWorkspaceBackend), agent_name='executor', inject_memory=True, max_tokens=2000)` — dir SHARED with `MemoryEngine` (D4) | `harness.memory.*` | Auto-injected memory per run; delegates get read-only injection as today |
| `Skills` | `Skills(directories=[<data_dir>/skills], missing_directories='skip', read_files=False)` over the existing SKILL.md folders; `INDEX.md` stays `SkillsEngine`-owned (D5) | `harness.skills.*` | Optional `include`/`exclude` slug filters; toolset exposes skill lookup to the executor |
| `AskUser` | `AskUser(answerer=None (deferred by default), id='ask_user')` — tool `ask_user_question`; events `AskUserRequestedEvent`/`AskUserAnsweredEvent` (`ctx.emit` → taskloop bus sink) | `harness.ask_user.*` | In task context the run returns `DeferredToolRequests` (D3); restart survival via the persisted message seed |
| `SubAgents` (nested only) | nested in-process helper agent entries (`max_depth=3`); NEVER wraps hermes/opencode (D1) | `harness.subagents.*` | Decompose/verify-style nested runs |
| `delegate_run` (custom) | custom `AbstractCapability` exposing `delegate_run(agent='hermes'\|'opencode', prompt, ...)` which calls the registered adapter's `run(spec)` and re-streams `StreamEvent`s into the executor run | `harness.delegation.*` | The mechanism by which Hermes and OpenCode act as delegated subagents (task DoD #2) without `SubAgents` entries; child-env rules untouched |

Explicitly NOT mounted (D6): `Coder`, `FileSystem`, `Shell`, `DockerContainer`,
`ModelRouter`. The executor's structured output streams to the session/task
transcript via the existing `StreamEvent(final|chunk)` kinds.

### Capability events on the bus (phase P8)

AskUser capability events are mirrored onto the existing `EventBus` topics
(additive; the closed `events.jsonl` kind registry is untouched):

- `harness.ask_user.requested` — `AskUserRequestedEvent` (CapabilityEvent base
  fields `kind`/`capability_id`/`tool_call_id`/`tool_name`)
- `harness.ask_user.answered` — `AskUserAnsweredEvent` (with
  `tool_call_id` + task id)

Scheduler task spawns keep flowing through taskloop unchanged (single-runner
pickup unchanged).

### Executor default runner (phase P7, the only behavior flip)

`tasks.runner` defaults to **`executor`** (the in-process v2 agent + harness
capabilities) since P7; `analyzed` restores the pre-migration behavior exactly
(router-analyzed agent + profile -> hermes/opencode CLI adapter). The flip is
merge-safe (single config default literal, no state migration); rollback lever
per environment: `BOB_HARNESS_TASKS_RUNNER=analyzed`.

<!-- append-anchor: P9 pydantic-ai v2 architecture end -->

## Related Documentation

- [Configuration Guide](./CONFIGURATION.md) - Detailed configuration options
- [Installation Guide](./INSTALLATION.md) - Setup instructions
- [Troubleshooting](./TROUBLESHOOTING.md) - Common issues and solutions
- [Hermes Agent Documentation](https://hermes-agent.nousresearch.com/docs) - Official Hermes Agent docs
