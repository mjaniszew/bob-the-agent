# Installation Guide

## System Requirements

| Requirement | Minimum | Recommended |
|-------------|---------|-------------|
| CPU | 4 cores | 8 cores |
| RAM | 4 GB | 8+ GB |
| Storage | 20 GB | 50 GB |
| GPU | Optional | NVIDIA with CUDA |

**Note:** The default setup runs 4 containers: one `agent` container (all agent profiles — main orchestrator plus multiplexed researcher/simple/coder) plus ollama, searxng, and valkey. For systems with less RAM, reduce the `agent` container's memory limits in `compose.yaml`.

## Prerequisites

### Docker

1. Install Docker Desktop (macOS/Windows) or Docker Engine (Linux)
   - macOS: https://docs.docker.com/desktop/install/mac-install/
   - Windows: https://docs.docker.com/desktop/install/windows-install/
   - Linux: https://docs.docker.com/engine/install/

2. Install Docker Compose v2 (included with Docker Desktop)
   ```bash
   docker compose version
   ```

### GPU Support (Optional)

For NVIDIA GPU acceleration:

1. Install NVIDIA drivers
2. Install NVIDIA Container Toolkit
3. Add GPU configuration to `compose.yaml`:
   ```yaml
   services:
     ollama:
       deploy:
         resources:
           reservations:
             devices:
               - driver: nvidia
                 count: all
                 capabilities: [gpu]
   ```

## Installation Steps

### Step 1: Get the Code

```bash
git clone <repository-url>
cd bob-the-agent
```

### Step 2: Configure Environment

```bash
cp .env.template .env
```

Edit `.env` with your settings:

```env
# Core
LOG_LEVEL=info

# Optional: Cloud Provider (via Ollama signin)
# Sign into Ollama after startup for cloud model access

# Optional: Discord Bot
DISCORD_BOT_TOKEN=your-token
# DISCORD_CLIENT_ID: legacy name, no longer referenced by installed Hermes (unverified)
# DISCORD_CLIENT_ID=your-client-id

# Optional: External services
SEARXNG_BASE_URL=http://searxng:8888
USER_X_COM_API_TOKEN=your-x-com-token
USER_XAI_SEARCH_API_KEY=your-xai-key

# Optional: AWS S3
USER_AWS_S3_BUCKET=your-bucket
USER_AWS_S3_REGION=us-east-1
USER_AWS_S3_ACCESS_KEY_ID=your-key
USER_AWS_S3_SECRET_ACCESS_KEY=your-secret
```

### Step 3: Build Image & Start Services

If you have runtime data from a previous per-agent-container install (`volumes/agent-main`, `volumes/agent-researcher`, ...), migrate it into the new single-volume layout before the first start (fresh installs can skip this):

```bash
bash src/scripts/migrate-volumes.sh volumes volumes/agent
```

All agent profiles run in a single `bob-the-agent:latest` image. Build it before starting:

```bash
# Build the agent image
docker build -t bob-the-agent:latest -f dockerfiles/Dockerfile.hermes .

# Start all services
docker compose up -d

# Check status (4 containers)
docker compose ps
```

The image build includes a small Node stage (`node:24.23.0-alpine`, pulled on the first build) that builds the React web dashboard from `src/bob-harness/web/`. Only the built static files are copied into `bob-the-agent:latest`, so the host needs no Node and the runtime image carries no UI build dependencies. Later builds reuse the cached npm download.

Alternative build options:
```bash
# Build and start in one step
./run-docker.sh

# Pull from registry instead of building locally
docker pull your-registry/bob-the-agent:latest
docker tag your-registry/bob-the-agent:latest bob-the-agent:latest
docker compose up -d
```

Expected containers:
- `bob-the-agent-ollama` — LLM inference
- `bob-the-agent` — Single Hermes Agent container (default profile `main` plus multiplexed researcher/simple/coder profiles under `/opt/data/hermes/profiles/`)
- `bob-the-agent-searxng` — Web search engine
- `bob-the-agent-valkey` — Cache for SearXNG

### Step 4: Ollama Models

On first boot, bootstrap runs a best-effort `ollama pull` (capped at 30 minutes) targeting the template default model, `glm-5.3-flash:cloud`. This is a cloud manifest pull — a short, metadata-backed operation, not a large local model download. Cloud model access requires signing in to Ollama after startup (optional, user choice):

```bash
# Sign into Ollama for cloud models (optional)
docker exec -it bob-the-agent-ollama ollama signin

# Pull the default cloud model manifest (bootstrap also does this automatically on first boot)
docker exec bob-the-agent-ollama ollama pull glm-5.3-flash:cloud
```

### Step 5: Verify Installation

```bash
# Check Ollama API
curl http://localhost:11434/api/tags

# Check main agent gateway
curl http://localhost:8642/health

# Check SearXNG
curl http://localhost:8888/healthz

# Check agent logs (all profiles)
docker compose logs agent --tail 5
```

Then open the web dashboard at `http://127.0.0.1:8181` and sign in with `BOB_HARNESS_UI_USERNAME` / `BOB_HARNESS_UI_PASSWORD` (see [Web UI login](./CONFIGURATION.md#web-ui-login)). If the page says `web UI not built`, see [Troubleshooting](./TROUBLESHOOTING.md#web-ui-says-503-web-ui-not-built).

### Step 6: Pair Discord Bot (Optional)

If using the Discord bot with Hermes Agent:

1. Ensure `DISCORD_BOT_TOKEN` is set in `.env`
2. Restart the agent: `docker compose restart agent`
3. Check logs for Discord connection: `docker compose logs agent | grep -i discord`

For detailed Discord setup instructions, see [Discord Setup](./DISCORD_SETUP.md).

## Platform-Specific Notes

### macOS

- Docker Desktop includes all necessary components
- Apple Silicon (M1/M2/M3/M4) works with ARM images
- GPU acceleration not available on Apple Silicon

### Windows

- Use WSL 2 for best performance
- Enable Docker Desktop WSL 2 backend
- GPU support requires WSL 2 with CUDA

### Linux

- Install Docker Engine and Docker Compose separately
- Add user to docker group: `sudo usermod -aG docker $USER`
- NVIDIA GPU requires nvidia-container-toolkit

## Managing the Agent Container

### Low Resource

All profiles run inside the single `agent` container — there are no per-agent services to disable. For systems with limited RAM, reduce the container's memory limits in `compose.yaml`:

```yaml
agent:
  deploy:
    resources:
      limits:
        memory: 4G
```

### Rebuild After Config Changes

When you change profile configuration files (partials, SOUL.md, etc.), rebuild the image (all profiles share one image):

```bash
# Rebuild the image
docker build -t bob-the-agent:latest -f dockerfiles/Dockerfile.hermes .

# Restart all services
docker compose up -d
```

### Working on the Web Dashboard

The dashboard source lives in `src/bob-harness/web/` (React + Vite + Tailwind + shadcn/ui). `scripts/web.sh` runs Node in Docker (`node:24.23.0-alpine`, `node_modules` in the named volume `bob-web-node-modules`), so you don't need Node on the host:

```bash
scripts/web.sh install        # npm ci
scripts/web.sh build          # build into src/bob-harness/bob_harness/gateway/static/app/ (gitignored)
scripts/web.sh test           # Vitest unit/component tests
scripts/web.sh test src/chat  # a subset of the tests
scripts/web.sh shell          # interactive shell in the Node container
```

A gateway started from the source tree picks up a rebuilt bundle on the next page load (no restart). The deployed container serves the bundle baked into the image, so rebuild the image (`docker build …` as above) and run `docker compose up -d agent` to ship UI changes.

## Updating

```bash
# Pull latest changes
git pull

# Rebuild the agent image
docker build -t bob-the-agent:latest -f dockerfiles/Dockerfile.hermes .

# Restart services
docker compose up -d
```

## Uninstalling

```bash
# Stop and remove containers
docker compose down

# Remove volumes (WARNING: deletes all agent data and models)
docker compose down -v

# Remove the agent image
docker rmi bob-the-agent:latest
```

## Next Steps

- Read [Configuration Guide](./CONFIGURATION.md) for detailed configuration options
- Read [Discord Setup](./DISCORD_SETUP.md) for Discord bot configuration
- Read [Troubleshooting](./TROUBLESHOOTING.md) for common issues
