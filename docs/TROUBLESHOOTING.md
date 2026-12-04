# Troubleshooting Guide

## Common Issues

### Container Issues

#### Containers Won't Start

**Symptoms**: `docker compose up` fails or containers exit immediately

**Solutions**:
1. Check logs: `docker compose logs`
2. Verify port availability:
   ```bash
   lsof -i :11434  # Ollama
   lsof -i :8642   # Main agent
   lsof -i :8888   # SearXNG
   ```
3. Ensure `.env` exists: `cp .env.template .env`
4. Rebuild image: `docker build --no-cache -t bob-the-agent:latest -f dockerfiles/Dockerfile.hermes .`

#### Out of Memory

**Symptoms**: Container crashes, slow performance, OOM kills

**Solutions**:
1. Check available memory: `docker stats`
2. Reduce memory limits in `compose.yaml` (all profiles share the single `agent` container):
   ```yaml
   agent:
     deploy:
       resources:
         limits:
           memory: 4G
   ```
3. Close unnecessary applications

### Ollama Issues

#### Ollama Container Unhealthy

**Symptoms**: Health check fails, agents can't connect to model provider

**Solutions**:
1. Check Ollama logs: `docker compose logs ollama`
2. Verify API endpoint:
   ```bash
   curl http://localhost:11434/api/tags
   ```
3. Pull the default model (a cloud manifest pull; run the sign-in step below first):
   ```bash
   docker exec bob-the-agent-ollama ollama pull glm-5.3-flash:cloud
   ```
4. Sign into Ollama for cloud models:
   ```bash
   docker exec -it bob-the-agent-ollama ollama signin
   ```

#### Model Not Found

**Symptoms**: "model not found" error in agent logs

**Solutions**:
1. List available models:
   ```bash
   docker exec bob-the-agent-ollama ollama list
   ```
2. Pull the model referenced in the profile's `hermes.partial.yml` (the pinned defaults are cloud models — run `ollama signin` first):
   ```bash
   docker exec bob-the-agent-ollama ollama pull glm-5.3-flash:cloud
   ```
3. Check model name spelling matches the partial config

#### Slow Inference

**Symptoms**: Responses take too long

**Solutions**:
1. Use cloud models for better performance (e.g., `glm-5.3-flash:cloud` main/simple/coder default, or `glm-5.3:cloud` researcher default)
2. Enable GPU if available
3. Increase `agent.max_turns` or `agent.gateway_timeout` in the profile's `hermes.partial.yml`

#### Stream Stale — Connection Killed Mid-Prefill

**Symptoms**: Log shows `Stream stale for Ns — no chunks received. Killing connection.` and long turns abort

**Cause**: Hermes' local stale-stream detector kills model connections that receive no chunks for 900s by default. On a CPU-only host, a fresh large prompt prefills slowly (e.g. ~20 tok/s for a ~16k-token prompt ≈ 13-15 minutes) and looks exactly like a stalled stream.

**Solutions**:
1. Raise the stale timeout in the affected profile's partial (`agent.local_stream_stale_timeout: 3600` is already pinned for CPU-only hosts)
2. Or raise `HERMES_API_TIMEOUT` in `.env` if the read timeout (not the stale detector) is what fires

#### Ollama Runtime Context Too Small

**Symptoms**: Error like "Ollama runtime context is too small for Hermes tool use", or garbled/truncated responses on large prompts

**Cause**: The ollama container defaults to a 4096-token context; Hermes' agent prompts (~16k tokens) are truncated to destruction. Hermes' minimum for reliable tool use is 65536.

**Solutions**:
1. Set `OLLAMA_CONTEXT_LENGTH=65536` (compose default) for the ollama container — `src/agents/*/hermes.partial.yml` pins `model.ollama_num_ctx` to 256000 for main/coder/researcher and 65536 for simple; `OLLAMA_CONTEXT_LENGTH=65536` (compose default) satisfies only the simple partial — raise it (e.g. 256000) to match the other profiles' pins
2. Restart the stack: `docker compose up -d --force-recreate ollama agent`

#### First Boot Takes Very Long

**Symptoms**: `agent` container stays "starting" (health) beyond the 120s `start_period`

**Cause**: On a first boot with an empty ollama volume, bootstrap auto-pulls the template default model (`glm-5.3-flash:cloud`, a cloud manifest pull rather than a large local download, capped at 30 minutes) before the gateway starts listening.

**Solutions**:
1. This is expected on the very first boot — watch progress with `docker compose logs -f agent`
2. Later boots skip the pull and start normally

### Agent Issues

#### Image Not Found

**Symptoms**: `docker compose up` fails with "image bob-the-agent:latest not found"

**Solutions**:
1. Build the image first:
   ```bash
   docker build -t bob-the-agent:latest -f dockerfiles/Dockerfile.hermes .
   ```
2. Or use the helper script: `./run-docker.sh`
3. Or pull from a registry (if configured):
   ```bash
   docker pull your-registry/bob-the-agent:latest
   docker tag your-registry/bob-the-agent:latest bob-the-agent:latest
   ```

#### Agent Won't Start

**Symptoms**: Agent container exits or restarts

**Solutions**:
1. Check logs:
   ```bash
   docker compose logs agent
   ```
2. Verify Hermes config was generated — check logs for "generating default (main) profile config"
3. Check Ollama connection:
   ```bash
   docker exec bob-the-agent ping ollama
   ```
4. Verify gateway port is available (8642)
5. Check volume mounts exist:
   ```bash
   ls -la volumes/agent/
   ```

#### Profile Lock — Two Agent Processes on One Profile

**Symptoms**: A profile fails to start with a lock error (e.g. "profile lock", "another instance is running"), or `hermes -p <profile>` exits immediately

**Cause**: Hermes takes a lock per profile directory. A second agent process targeting the same profile as the multiplexed gateway (or an orphaned lock after an unclean container kill) cannot start.

**Solutions**:
1. Never run `hermes -p main ...` inside the container — the gateway already owns the `main` profile; delegate to the secondary profiles (`researcher`, `simple`, `coder`) instead
2. If the lock is orphaned (e.g. after a crash), remove the stale lock file and restart:
   ```bash
   docker exec bob-the-agent rm -f /opt/data/hermes/profiles/<name>/gateway.lock
   docker compose restart agent
   ```

#### Gateway Session Cannot Reach Other Profiles

**Symptoms**: `message_agent` from a gateway (multiplexed) session fails to deliver to another profile, or no response arrives

**Cause**: Upstream Hermes limitation — a multiplexed gateway session cannot message other profiles (tracked in Hermes issue #91260). The per-profile Bot Chat sessions created at bootstrap are the future messaging path.

**Solutions**:
1. Use the `delegate-profile` skill instead — it runs `hermes -p <profile> chat --oneshot` in-process, which works today (foreground or background with `check_task` polling)

#### Config Generation Errors

**Symptoms**: Agent fails to start, config merge errors

**Solutions**:
1. Check the profile's partial YAML for syntax errors
2. Verify `hermes.template.yaml` exists at `/app/config/hermes.template.yaml`
3. Check the merged config:
   ```bash
   docker exec bob-the-agent cat /opt/data/config.yaml
   ```
4. Remove the generated config to force regeneration:
   ```bash
   docker compose stop agent
   rm volumes/agent/config.yaml
   docker compose start agent
   ```
5. The one-time `config.yaml.pre-reconcile.bak` snapshot (taken before the first reconcile of a migrated config) can be restored if a reconcile went wrong

#### bob-harness YAML-only Settings Ignored (logfire, rate limits, scheduler)

**Symptoms**: the harness boots fine, but YAML-only settings in `/opt/data/bob-harness/config.yaml` appear to have no effect (e.g. Logfire instrumentation not active despite `logfire.enabled: true`, rate limits/scheduler jobs back at default values)

**Cause**: the container env is missing `BOB_HARNESS_CONFIG: /opt/data/bob-harness/config.yaml`. Then `load_config()` looks for `./config.yaml` in the CWD (`/app`), finds none, and **silently** falls back to built-in defaults — no hard error, every YAML-only setting is discarded. Only flat `BOB_HARNESS_*` env vars still apply. Fixed in commit `ec2dd44` via the compose env; older images may still lack it.

**Solutions**:
1. Verify the env is passed through:
   ```bash
   docker exec bob-the-agent printenv BOB_HARNESS_CONFIG   # expect /opt/data/bob-harness/config.yaml
   ```
2. Verify the bob-harness actually logged a config load from that path at boot:
   ```bash
   docker compose logs agent | grep -i "config"
   ```
3. Recreate the container after updating `compose.yaml` (env changes need a recreate, not a restart):
   ```bash
   docker compose up -d --force-recreate agent
   ```

#### Logfire Not Exporting

**Symptoms**: `logfire.enabled: true` in the harness config, "Logfire enabled" in the bob-harness logs, but no traces appear in the Logfire UI

**Solutions**:
1. Check `LOGFIRE_TOKEN` is set in your `.env` (see `.env.template`) and reaches the container: `docker exec bob-the-agent printenv LOGFIRE_TOKEN` — the token is the ingest credential; without it nothing is exported
2. Check for `Failed to configure Logfire:` errors in the bob-harness logs — supervisor instrumentation is best-effort by design: it logs and continues rather than failing the boot
3. Traces from the router brain appear as agents named `route_agent` / `analyze_agent` (service name `bob-harness`); confirm you are looking at the right service in the Logfire UI

#### Specific Profile Issues

All profiles run in the single `agent` container. For profile-specific errors, check the container logs and the profile's own logs:

```bash
# Container (all profiles)
docker compose logs agent

# Per-profile session/state under the volume
ls -la volumes/agent/profiles/<name>/
```

#### Coder Profile Issues

##### OpenCode CLI Not Installed

**Symptoms**: Coder profile tasks fail with "opencode: command not found"

**Solutions**:
1. OpenCode CLI is installed at image build (`npm install -g opencode-ai@1.18.32`, a deliberate version pin). Rebuild the image if it is missing:
   ```bash
   docker build -t bob-the-agent:latest -f dockerfiles/Dockerfile.hermes .
   docker compose up -d --force-recreate agent
   ```
2. Manually install OpenCode CLI in the container:
   ```bash
   docker exec bob-the-agent npm install -g opencode-ai@1.18.32
   ```
3. Verify installation:
   ```bash
   docker exec bob-the-agent opencode --version
   ```

##### OpenCode Config Not Generated

**Symptoms**: OpenCode uses default configuration instead of project-specific settings

**Solutions**:
1. Check if the config file exists:
   ```bash
   docker exec bob-the-agent cat /opt/data/opencode/opencode.jsonc
   ```
2. Check if the template exists:
   ```bash
   docker exec bob-the-agent cat /app/config/opencode.template.jsonc
   ```
3. Remove existing config and restart to force regeneration:
   ```bash
   docker exec bob-the-agent rm -f /opt/data/opencode/opencode.jsonc
   docker compose restart agent
   ```

##### Coder Profile Out of Memory

**Symptoms**: Container crashes or is OOM-killed during large coding tasks (Hermes + OpenCode CLI in the same container)

**Solutions**:
1. The agent container has 8G limits. If this is still insufficient:
   ```yaml
   agent:
     deploy:
       resources:
         limits:
           memory: 12G
   ```
2. Check current memory usage:
   ```bash
   docker stats bob-the-agent
   ```
3. For resource-constrained systems, delegate fewer coding tasks or use a smaller model for the coder profile.

##### Projects Workspace Issues

**Symptoms**: OpenCode cannot find or access project files

**Solutions**:
1. Verify the projects directory exists and is mounted:
   ```bash
   docker exec bob-the-agent ls -la /app/projects
   ```
2. Check host-side directory:
   ```bash
   ls -la ./volumes/projects/
   ```
3. Ensure the directory has proper permissions:
   ```bash
   docker exec bob-the-agent chmod -R 755 /app/projects
   ```

### SearXNG Issues

#### Search Not Working

**Symptoms**: Web search returns errors or no results

**Solutions**:
1. Check if SearXNG is running:
   ```bash
   docker compose ps searxng
   ```
2. Check SearXNG logs:
   ```bash
   docker compose logs searxng
   ```
3. Verify SearXNG API:
   ```bash
   curl "http://localhost:8888/search?q=test&format=json"
   ```
4. Check Valkey (Redis) is healthy:
   ```bash
   docker compose ps valkey
   docker exec bob-the-agent-valkey valkey-cli ping
   ```

#### Web UI login: "not configured" or always "Invalid username or password"

**Symptoms**: `/login` says "Web UI login is not configured", or every sign-in is rejected.

**Solution**: Set `BOB_HARNESS_UI_USERNAME` / `BOB_HARNESS_UI_PASSWORD` in `.env` (compose passes both through; an empty password disables the login), then recreate the container so `.env` is re-read: `docker compose up -d agent`. Check the values inside the container without printing the password: `docker exec bob-the-agent sh -c 'test -n "$BOB_HARNESS_UI_PASSWORD" && echo password-set; echo "$BOB_HARNESS_UI_USERNAME"'`. Scripts can still use the `X-API-Key` header.

#### Web UI Says 503 `web UI not built`

**Symptoms**: `http://127.0.0.1:8181/` (or `/login`, `/chat`, …) answers `503` with `web UI not built — run scripts/web.sh build`.

**Cause**: the React bundle (`bob_harness/gateway/static/app/index.html`) is missing. The image builds it in its Node stage, so this usually means a gateway run from a source checkout (tests, dev) or an image built before task 28.

**Solution**: in a source checkout run `scripts/web.sh build`; no restart needed, the bundle is looked up per request. For the container, rebuild the image (`docker build -t bob-the-agent:latest -f dockerfiles/Dockerfile.hermes .`) and run `docker compose up -d agent`. If the Node stage fails, check that Docker can pull `node:24.23.0-alpine`.

#### Web UI Shows A Blank Page After An Update

**Symptoms**: an empty white/dark page, or a console error about a missing `/assets/index-….js`.

**Cause**: the browser still runs an old page that points at bundle files from the previous build. `index.html` is sent with `Cache-Control: no-store`, so a reload normally fixes it.

**Solution**: hard-refresh (Ctrl+Shift+R / Cmd+Shift+R). If that does not help, check that the asset loads: `curl -sI http://127.0.0.1:8181/assets/<file>.js` should be `200`.

#### Web UI Layout Stuck (Menu Or Sessions Panel Always Collapsed)

The left menu and the chat sessions panel remember their collapsed state in the browser's `localStorage` (`bob.sidebar`, `bob.sessionsPanel`). Use the toggle buttons, or clear them in the browser dev tools console: `localStorage.removeItem('bob.sidebar'); localStorage.removeItem('bob.sessionsPanel')`, then reload. These keys are layout preferences only; the theme is stored in the `bob_harness_theme` cookie.

### Discord Bot Issues

#### Bot Offline

**Symptoms**: Bot shows as offline in Discord

**Solutions**:
1. Verify `DISCORD_BOT_TOKEN` in `.env`
2. Check the agent container's logs for Discord errors:
   ```bash
   docker compose logs agent | grep -i discord
   ```
3. Restart the agent: `docker compose restart agent`

#### Commands Not Working

**Symptoms**: Picking a slash command shows "The application did not respond", or the `/` menu lists old Hermes commands (`/model`, `/yolo`, `/resume`, ...)

**Cause**: the bot application's global slash commands are stale (registered by the legacy Hermes Discord gateway) and nothing answers them. bob-harness replaces them with its own commands (`/help /sessions /session /new /clear /status /stop`) on every start.

**Solutions**:
1. Check the sync in the logs:
   ```bash
   docker compose logs agent | grep -i "slash command"
   ```
   Expect `discord slash commands synced: clear, help, new, session, sessions, status, stop`. `sync failed` usually means the bot was invited without the `applications.commands` scope — re-invite it with that scope.
2. Make sure `BOB_HARNESS_DISCORD_SYNC_COMMANDS` is not `false` in `.env` (default `true`), then `docker compose restart agent`.
3. Reload the Discord client (Ctrl/Cmd+R) — it caches the command list.
4. Each handled command logs `command /<name> surface=discord ok=<bool>`; a missing line means the interaction never reached bob-harness (check `DISCORD_BOT_TOKEN` and the allowlist).
5. Without `DISCORD_ALLOWED_USERS`/`DISCORD_ALLOWED_ROLES`, `/sessions`, `/session` and `/clear` only list/resume/delete Discord sessions (web sessions stay hidden) — by design.

#### Commands Typed As Text

Text messages starting with a registered command (e.g. `/sessions` sent as a plain message) are handled by the same harness command layer; any other `/word` gets "unknown command — try /help" and is never sent to an agent. Text like `/etc/hosts what is this?` is not command-shaped and goes to the agent as usual.

#### Running Session: `queued`, `[stopped]`, `run owned by the task loop/scheduler`

Older builds refused to resume a session while its agent was running (`busy (agent_running) — try again when the run finishes`) and the web chat answered such messages with a 409. That is gone: running sessions can be resumed, questioned and stopped from every surface (see [ARCHITECTURE.md → Running sessions](ARCHITECTURE.md#running-sessions)).

- **`queued (1) — runs when the current agent run finishes · /stop to interrupt`**: your message arrived while the agent was still running. It is kept and, together with any other queued messages, runs as one follow-up turn when the run ends. To change course instead, `/stop` and then send the new instruction.
- **`[harness] dropped N queued message(s) — the run did not end cleanly`**: the run ended in a failed state, so the queued follow-up was not started. Send the message again. Queued messages are also dropped (logged only) when the container shuts down.
- **`[stopped] stopped by user`** (Discord: `⏹️ [stopped] stopped by user`): the run was interrupted with `/stop` (or the web **Stop** button). The agent's process group was killed and queued messages were dropped; the reply lists them (`dropped 1 queued message: "…"`). The session accepts the next message. Check that nothing survived: `docker exec bob-the-agent sh -c 'ps -eo pid,args | grep -E "[o]pencode|[h]ermes"'`.
- **`the run in session ABCD2345 is already finishing`**: the agent had already produced its final answer when `/stop` arrived; nothing was cancelled.
- **`nothing running in session ABCD2345`**: the run ended before `/stop` arrived.
- **`session busy: agent_running (run owned by the task loop/scheduler)`** (web 409; Discord adds ` — /new to start a fresh conversation`) and **`this run is owned by the task loop/scheduler — not stoppable from chat`**: the session is being run by the task loop or scheduler, not by a chat turn. It can be resumed and read, but messages cannot be queued and it cannot be stopped from chat. The web chat shows a read-only `agent running (task loop/scheduler)` banner without Stop. Wait for the task to finish, or start a fresh conversation with `/new`.
- **`/stop is not available in terminal — run /stop from the web UI or Discord`**: the terminal CLI is a separate process with no handle on the run; `docker exec bob-the-agent bob-harness session <id>` still shows its progress (from `sessions/<ID>/run.json`).
- **Web banner stays after the run ended**: the page refreshes the run every 15 s and after a stream reconnect; reload the page if it persists. A `run.json` left by a crashed process is removed at the next start.

#### `/clear` Says Busy

**Symptoms**: `session ABCD2345 is busy (agent_running) — try again when the run finishes`, `cannot clear busy sessions (relaying) — wait for the runs to finish`, or a bulk clear ending in `(N busy, skipped)`

**Cause**: sessions in `routing`, `agent_running` or `relaying` are mid-run and are never deleted. **Solution**: wait for the run to finish (`/sessions` shows the state), then run `/clear` again.

#### Web Says `unknown session id` After A Clear

**Symptoms**: the web chat answers a normal message with `unknown session id`

**Cause**: the page is still pinned to a session that was cleared from another surface (Discord or `docker exec bob-the-agent bob-harness clear …`). **Solution**: send `/new` (or `/clear`, which replies `session ABCD2345 no longer exists — nothing to clear` and unpins it) or reload the page.

#### `/clear` Says `could not delete session …`

**Symptoms**: `could not delete session ABCD2345: <reason>` (e.g. `Permission denied`)

**Cause**: a filesystem error while moving `sessions/<ID>/` into the trash folder `/opt/data/bob-harness/state/trash/` (permissions, read-only or full volume). The move is atomic, so nothing was deleted: the session is still listed and usable. **Solution**: check the data volume (`docker exec bob-the-agent ls -la /opt/data/bob-harness/sessions/ABCD2345 /opt/data/bob-harness/state`), fix permissions/space, and run `/clear ABCD2345` again.

If the move succeeded but cleaning up the trash copy failed, `/clear` still reports success and the logs show a `could not clean up /opt/data/bob-harness/state/trash/ABCD2345-<hex>` warning. That leftover folder is no longer a session (boot replay and `/sessions` never see it) and can be removed by hand: `docker exec bob-the-agent rm -rf /opt/data/bob-harness/state/trash/ABCD2345-<hex>`.

### Network Issues

#### Services Can't Communicate

**Symptoms**: Connection refused between containers

**Solutions**:
1. Check Docker network:
   ```bash
   docker network ls
   docker network inspect bob-the-agent-network
   ```
2. Verify service names match in config
3. Recreate network:
   ```bash
   docker compose down
   docker compose up -d
   ```

#### External Access Issues

**Symptoms**: Can't access from external network

**Solutions**:
1. Check firewall rules
2. Verify port binding is correct
3. Use reverse proxy for production

## Diagnostic Commands

```bash
# View all logs
docker compose logs

# Follow the agent container (all profiles)
docker compose logs -f agent

# Check container status
docker compose ps

# Inspect container
docker inspect bob-the-agent

# Check resource usage
docker stats

# Enter container shell
docker exec -it bob-the-agent bash

# Test main agent health
curl http://localhost:8642/health

# Check Ollama
docker exec bob-the-agent-ollama ollama list

# Test SearXNG
curl "http://localhost:8888/search?q=test&format=json"

# View generated config (main profile; secondary profiles under volumes/agent/profiles/<name>/)
docker exec bob-the-agent cat /opt/data/config.yaml

# View agent SOUL.md
docker exec bob-the-agent cat /opt/data/SOUL.md

# Verify OpenCode is installed
docker exec bob-the-agent opencode --version

# Check agent volume (profiles under profiles/)
ls -la volumes/agent/
ls -la volumes/agent/profiles/

# Check projects workspace
ls -la volumes/projects/
```

## Getting Help

1. Check this troubleshooting guide
2. Review [Hermes Agent docs](https://hermes-agent.nousresearch.com/docs)
3. Check [Ollama docs](https://ollama.com/docs)
4. Open an issue with:
   - Error logs
   - `docker compose config` output
   - Steps to reproduce
