# Discord Bot Setup

## Overview

Bob The Agent includes a Discord bot powered by the Hermes Agent framework for managing tasks through Discord slash commands and natural language interaction. The bot is served by the single `agent` container's gateway (default `main` profile) — it connects outbound to Discord, so no inbound port is needed.

## Prerequisites

- A Discord account
- A Discord server where you have admin permissions
- The bot token and client ID configured in `.env`

## Step 1: Create Discord Application

1. Go to [Discord Developer Portal](https://discord.com/developers/applications)
2. Click "New Application"
3. Name it (e.g., "Bob The Agent")
4. Copy the **Application ID** (`DISCORD_CLIENT_ID` is a legacy name, no longer referenced by installed Hermes (unverified))

## Step 2: Create Bot User

1. Navigate to "Bot" in the left sidebar
2. Click "Add Bot"
3. Click "Reset Token" to generate a new token
4. Copy the token (this is your `DISCORD_BOT_TOKEN`)
5. Save changes

### Important Bot Settings

Enable these Privileged Gateway Intents:
- ✅ Message Content Intent
- ✅ Server Members Intent (optional)
- ✅ Presence Intent (optional)

## Step 3: Configure Environment

Add to your `.env` file:

```env
DISCORD_BOT_TOKEN=your-bot-token-here
# DISCORD_CLIENT_ID: legacy name, no longer referenced by installed Hermes (unverified)
# DISCORD_CLIENT_ID=your-application-id-here
```

## Step 4: Invite Bot to Server

1. Go to "OAuth2" > "URL Generator" in Developer Portal
2. Select scopes:
   - ✅ `bot`
   - ✅ `applications.commands`
3. Select permissions:
   - ✅ Send Messages
   - ✅ Use Slash Commands
   - ✅ Embed Links
   - ✅ Read Message History
4. Copy the generated URL
5. Open URL in browser
6. Select your server and authorize

## Step 5: Verify Bot Works

1. Restart the agent container:
   ```bash
   docker compose restart agent
   ```

2. Check logs:
   ```bash
   docker compose logs agent | grep -i discord
   ```

3. Test in Discord by sending a message or using commands
4. When asked to pair bot for the first time, you have to do it in the agent container using the hermes CLI (installed on PATH in the image) and the pairing token provided by the bot through Discord:

```bash
docker exec -it bob-the-agent hermes pairing approve discord TOKEN
```

## Usage

Hermes Agent's Discord integration supports natural language interaction. The bot responds to messages and can use all configured skills and tools.

### Key Features

- **Natural language interaction** — Talk to the bot normally in channels
- **Threaded conversations** — The bot can auto-create threads for longer discussions
- **Reactions** — The bot uses emoji reactions to acknowledge messages
- **Slash commands** — the harness commands below, registered by bob-harness on startup

### Harness commands

The bot handles these itself (never sent to an agent):

| Command | What it does |
|---------|--------------|
| `/help` | List available commands |
| `/sessions` | List recent sessions, newest first |
| `/session "<id>"` | Resume a session by id |
| `/new` | Start a fresh conversation (archives the current one, opens a new thread; a running session is not archived and keeps streaming where it started) |
| `/clear [id\|status]` | Delete a session by id, every session in a status (`idle`, `archived`, `failed`, …), or the current one (no argument). Busy sessions are never deleted |
| `/status` | Harness status report (plus an `agent running: …` line when this channel's session is running) |
| `/stop` | Stop the agent running in this channel's session and drop its queued messages |

These are registered as Discord **slash (application) commands** by bob-harness itself: on the first connect after startup the bot overwrites the application's global command list with exactly `/help`, `/sessions`, `/session`, `/new`, `/clear`, `/status` and `/stop` (log line `discord slash commands synced: clear, help, new, session, sessions, status, stop`). This replaces any stale commands an earlier gateway registered for the same application (e.g. the legacy Hermes list with `/yolo`, `/model`, ...). Picking a slash command in Discord sends an interaction; the harness answers it with the same command layer (allowlist included; a user who is not allowed gets an ephemeral `not allowed`). `/session` takes the id as its `id` option; `/clear` has an optional `target` option (session id or status; empty = the current session). Typing the command as plain text (`/session "ABCD2345"`) still works too.

- The global commands are re-synced (bulk overwrite) on every bob-harness start; this is idempotent (the same list is written each time), and `BOB_HARNESS_DISCORD_SYNC_COMMANDS=false` disables it.
- Set `BOB_HARNESS_DISCORD_SYNC_COMMANDS=false` (or `0` / `no`) to skip the sync and leave the application's commands untouched; default is to sync. A failed sync is logged (`discord slash command sync failed: ...`) and the bot keeps running.
- Discord clients cache command suggestions: after a sync, reload the client (Ctrl/Cmd+R) if old commands still show up.
- Each command is logged as `command /<name> surface=discord ok=<bool>`.

`/session "<id>"` makes this channel continue that session, including sessions started on the web. This also works while either session is running: a running target shows its history plus an `agent running: <agent> for <elapsed> · last: <status>` line, and a running session you switch away from keeps posting its remaining output to the channel where it started. Unknown commands such as `/foo` reply `unknown command /foo — try /help`.

Without a user/role allowlist (`DISCORD_ALLOWED_USERS` / `DISCORD_ALLOWED_ROLES`), /sessions and /session only see Discord sessions: web, task and other sessions are neither listed nor resumable (they read as `unknown session`). Configure an allowlist to resume web sessions from Discord. The same rule applies to `/clear`: without an allowlist it only deletes Discord sessions.

`/clear` permanently deletes the session's `sessions/<ID>/` directory (result files and project workdirs are kept). Clearing the channel's current session posts the result line (`cleared session ABCD2345 — <title>`) and then opens a fresh thread like `/new` (nothing is archived; the deleted session is gone). A busy session is refused: `session ABCD2345 is busy (agent_running) — try again when the run finishes`.

#### Running sessions: queue, progress, stop

- A message sent while the session's agent is still running is not refused: it is queued (`queued (1) — runs when the current agent run finishes · /stop to interrupt`). When the run ends, all queued messages run together as one follow-up turn.
- `/status` (or `/session "<id>"`) shows how long the agent has been running and its last progress line.
- `/stop` interrupts the agent (its process is killed) and drops queued messages: `stopped the running agent in session ABCD2345` (plus `dropped 1 queued message: "…"`). The run ends with `⏹️ [stopped] stopped by user`, and the session accepts your next message. If the agent was already delivering its answer, `/stop` replies `the run in session ABCD2345 is already finishing`.
- `/new` while the session is running opens a fresh thread without archiving the running session; its output keeps arriving in the original channel.
- Sessions run by the task loop or scheduler can be resumed and read, but not stopped or messaged from chat: `/stop` replies `this run is owned by the task loop/scheduler — not stoppable from chat`, a message replies `session busy: agent_running (run owned by the task loop/scheduler) — /new to start a fresh conversation`.

### How replies look in Discord

Discord shows only the agent's answer, with no technical info:

- While the agent works, the bot posts one short line, `⏳ working on: <task title>` (small grey text). When the run finishes, that message is edited into the reply.
- The reply is the user-facing response only. The route line (`[routed to …]`), streamed progress, tool activity and the hermes session footer (`Resume this session with:`, `Session:`, …) are not shown. They are still recorded: open the session in the web UI (or replay it there with `/session`) to see them.
- Long replies are split into several messages at paragraph or line breaks. A code block that spans two messages is closed and reopened, so each message renders correctly. Nothing is dropped.
- A failed run shows `⚠️ run failed: <reason>`, and an empty reply shows `(empty reply)`.
- `/sessions`, `/session`, `/status` and `/help` output is shown in a code block so the columns line up. `/clear` output and short errors such as `unknown command /foo — try /help` stay plain text.

### Discord Configuration

Discord bot behavior is configured in `hermes.template.yaml` under the `discord` section:

```yaml
discord:
  require_mention: true          # Only respond when mentioned
  auto_thread: true              # Auto-create threads for conversations
  reactions: true                 # Use emoji reactions
```

## Troubleshooting

### Bot Not Responding

1. Check if bot is online in Discord
2. Verify token and client ID are correct in `.env`
3. Check the agent container's logs for Discord errors:
   ```bash
   docker compose logs agent | grep -i discord
   ```

### Commands Not Appearing

1. Check the logs for `discord slash commands synced: ...` (or `sync failed` / `sync skipped`):
   ```bash
   docker compose logs agent | grep -i "slash command"
   ```
2. Make sure `BOB_HARNESS_DISCORD_SYNC_COMMANDS` is not set to `false`, then restart the agent container: `docker compose restart agent`
3. Reload the Discord client (Ctrl/Cmd+R) — it caches command suggestions
4. Verify the bot was invited with the `applications.commands` scope

### "The application did not respond"

The slash command you picked is not one bob-harness answers — usually a stale command from an earlier gateway still cached by the client. Check that the sync ran (see above) and reload the Discord client.

### Permission Errors

1. Ensure bot has required permissions in Discord
2. Re-invite bot with correct permissions
3. Check server role settings

## Security

### Token Security

- Never share your bot token
- Regenerate if compromised
- Use environment variables (never commit to git)

### Server Permissions

- Only invite to trusted servers
- Use minimal required permissions
- Regularly audit bot access
