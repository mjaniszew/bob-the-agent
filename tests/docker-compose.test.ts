import * as fs from 'fs';
import * as path from 'path';

const ROOT = path.join(__dirname, '..');
const read = (rel: string) => fs.readFileSync(path.join(ROOT, rel), 'utf8');
const composeText = () => read('compose.yaml');
const dockerfileText = () => read('dockerfiles/Dockerfile.hermes');
// The runtime (final) stage = everything from the last FROM line. Earlier
// stages (the node web build) may run npm builds; the runtime stage may not.
const runtimeStage = () => {
  const d = dockerfileText();
  const idx = [...d.matchAll(/^FROM\s/gm)].pop()?.index ?? 0;
  return d.slice(idx);
};
const dockerAvailable = process.env.DOCKER_TESTS === '1';
// Tests that drive REAL model inference (minutes of runtime on CPU-only
// ollama) are additionally gated behind OLLAMA_LIVE_TESTS=1. User decision
// 2026-09-21: local CPU inference made this verification hang/timeout, so it
// is skipped in the standard suite; the user verifies inference separately
// (later, against cloud models).
const liveInference = process.env.OLLAMA_LIVE_TESTS === '1';
const testLive = liveInference ? test : test.skip;

describe('Dockerfile.hermes', () => {
  test('pins the newest Hermes base image (>= v0.21.2 required for profile isolation fixes)', () => {
    expect(dockerfileText()).toMatch(/FROM nousresearch\/hermes-agent:v2026\.9\.14/);
  });

  test('does not override the image entrypoint (s6-overlay must stay PID 1)', () => {
    // \s* + case-insensitive: Docker allows leading whitespace and lowercase
    // keywords; still line-anchored so explanatory comments do not match.
    expect(dockerfileText()).not.toMatch(/^\s*ENTRYPOINT/im);
  });

  test('installs OpenCode CLI in the shared image (coder two-layer, single container)', () => {
    expect(dockerfileText()).toMatch(/npm install -g opencode-ai@1\.18\.32/);
  });

  test('copies the bob-harness package into the image (pre-rename paths gone)', () => {
    const d = dockerfileText();
    expect(d).toMatch(/COPY \.\/src\/bob-harness\/ \/app\/bob-harness\//);
    expect(d).not.toMatch(/\/app\/harness|\/opt\/harness-venv|02-harness-only/);
  });

  test('builds the bob-harness venv from the runtime-only lock', () => {
    // uv ships in the base image; the supervisor comes from requirements.lock
    // (3.13-era pin) and the venv must belong to the hermes user.
    expect(dockerfileText()).toMatch(/uv venv \/opt\/bob-harness-venv --python 3\.13/);
    expect(dockerfileText()).toMatch(/uv pip install --python \/opt\/bob-harness-venv\/bin\/python/);
    expect(dockerfileText()).toMatch(/-r \/app\/bob-harness\/requirements\.lock/);
    expect(dockerfileText()).toMatch(/chown -R hermes:hermes \/opt\/bob-harness-venv/);
  });

  test('per-skill installs replace the tsc build layer', () => {
    expect(dockerfileText()).toMatch(/npm ci --omit=dev/);
    expect(dockerfileText()).toMatch(/RUN --mount=type=cache,target=\/root\/\.npm/);
    expect(dockerfileText()).not.toMatch(/WORKDIR \/app\/skills/);
    expect(runtimeStage()).not.toMatch(/npm run build/);
    expect(dockerfileText()).toMatch(/chmod -R \+x \/app\/skills\/\*\/scripts\//);
    expect(dockerfileText()).not.toMatch(/\/app\/scripts\/skill-runner\.mjs/);
  });

  test('builds the web UI in a node stage and ships only the bundle', () => {
    const d = dockerfileText();
    expect(d).toMatch(/^FROM node:24\.\d+\.\d+-alpine AS web$/m); // pinned, same as scripts/web.sh
    const pin = d.match(/^FROM (node:\S+) AS web$/m)?.[1];
    expect(read('scripts/web.sh')).toContain(`BOB_WEB_NODE_IMAGE:-${pin}`);
    expect(d).toMatch(/npm ci/);
    expect(d).toMatch(/RUN npm run build/);
    expect(runtimeStage()).toMatch(/FROM nousresearch\/hermes-agent:/);
    const rt = runtimeStage();
    const copyHarness = rt.indexOf('COPY ./src/bob-harness/ /app/bob-harness/');
    const copyWeb = rt.indexOf(
      'COPY --from=web /w/bob_harness/gateway/static/app/ /app/bob-harness/bob_harness/gateway/static/app/',
    );
    expect(copyHarness).toBeGreaterThan(-1);
    expect(copyWeb).toBeGreaterThan(copyHarness);
  });

  test('.dockerignore keeps node_modules and the local bundle out of the context', () => {
    const di = read('.dockerignore');
    expect(di).toMatch(/^\*\*\/node_modules\/$/m);
    expect(di).toMatch(/^src\/bob-harness\/bob_harness\/gateway\/static\/app\/$/m);
    expect(di).toMatch(/^\*\*\/\.ui-shots\/$/m);
  });

  test('pre-creates workspace dirs chowned to hermes (CMD drops to hermes user)', () => {
    expect(dockerfileText()).toMatch(/mkdir -p \/app\/projects \/app\/results/);
    expect(dockerfileText()).toMatch(/chown hermes:hermes \/app\/projects \/app\/results/);
  });

  test('does not install the NATS python client', () => {
    expect(dockerfileText()).not.toMatch(/nats-py/);
  });

  test('no coder-specific entrypoint remains', () => {
    expect(dockerfileText()).not.toMatch(/coder-entrypoint\.sh/);
    expect(dockerfileText()).not.toMatch(/hermes-entrypoint\.sh/);
  });
});

describe('compose.yaml infrastructure services', () => {
  test('keeps ollama, searxng and valkey services unchanged', () => {
    const c = composeText();
    expect(c).toMatch(/ollama:\s*\n/);
    expect(c).toMatch(/searxng:\s*\n/);
    expect(c).toMatch(/valkey:\s*\n/);
  });
});

describe('compose.yaml single-agent architecture', () => {
  // Slice out just the `agent:` service block. Several asserted keys
  // (memory: 4G, the ollama tcp healthcheck shape) also appear in infra
  // services — agent-block-scoped regexes keep those assertions honest
  // (Task 4 quality review).
  const agentBlock = () => {
    const m = composeText().match(/^  agent:\n([\s\S]*?)(?=^  \w|^#|^\w)/m);
    if (!m) throw new Error('agent service block not found in compose.yaml');
    return m[1];
  };

  test('has exactly one agent service named "agent"', () => {
    const c = composeText();
    expect(c).toMatch(/^  agent:\s*$/m);
    expect(c).not.toMatch(/^  agent-main:\s*$/m);
    expect(c).not.toMatch(/^  researcher:\s*$/m);
    expect(c).not.toMatch(/^  simple-agent:\s*$/m);
    expect(c).not.toMatch(/^  coder:\s*$/m);
  });

  test('has no NATS service and no NATS url anywhere', () => {
    const c = composeText();
    expect(c).not.toMatch(/^  nats:\s*$/m);
    expect(c).not.toMatch(/NATS_URL/);
    expect(c).not.toMatch(/nats:/);
  });

  test('no per-service AGENT_NAME env pattern remains', () => {
    expect(composeText()).not.toMatch(/AGENT_NAME/);
  });

  test('agent service mounts single volume ./volumes/agent at /opt/data', () => {
    const b = agentBlock();
    expect(b).toMatch(/\.\/volumes\/agent:\/opt\/data/);
    const c = composeText();
    expect(c).not.toMatch(/agent-main:\/opt\/data/);
    expect(c).not.toMatch(/agent-researcher:\/opt\/data/);
    expect(c).not.toMatch(/agent-simple:\/opt\/data/);
    expect(c).not.toMatch(/agent-coder:\/opt\/data/);
  });

  test('agent keeps results and projects mounts', () => {
    const b = agentBlock();
    // projects is user-configurable (USER_PROJECTS_FOLDER) with the default
    // ./volumes/projects — a literal-only match was stale and broke here.
    expect(b).toMatch(/\.\/volumes\/results:\/app\/results/);
    expect(b).toMatch(/\$\{USER_PROJECTS_FOLDER:-\.\/volumes\/projects\}:\/app\/projects/);
  });

  test('agent resource limits: 2 CPUs reserved and capped, 4G reserved / 8G limit', () => {
    const b = agentBlock();
    expect(b).toMatch(/reservations:\s*\n\s+cpus: 2\s*\n\s+memory: 4G/);
    expect(b).toMatch(/limits:\s*\n\s+cpus: 2\s*\n\s+memory: 8G/);
  });

  test('agent runs bootstrap.sh as command and exposes the harness gateway on 8181 loopback only', () => {
    const b = agentBlock();
    expect(b).toMatch(/command: \["\/app\/scripts\/bootstrap\.sh"\]/);
    // Loopback-only (user decision, 2026-09-19): the harness gateway (8181)
    // is API-key secured and nothing documented needs LAN exposure (health
    // checks and tests use localhost, Discord connects outbound). Remote
    // access via SSH tunnel if ever needed.
    expect(b).toMatch(/- "127\.0\.0\.1:8181:8181"/);
    // The removed dashboard-era port literals must be gone from the file.
    expect(composeText()).not.toMatch(/8642/);
    expect(composeText()).not.toMatch(/9119/);
  });

  test('agent no longer sets HERMES_YOLO_MODE (denylisted in v0.21)', () => {
    expect(composeText()).not.toMatch(/HERMES_YOLO_MODE/);
  });

  test('agent pins the per-agent folder split (hermes / opencode) at compose level', () => {
    const b = agentBlock();
    // Task 23: docker exec must see the pinned values, so they are set at
    // compose level (image ENV cannot be overridden per-exec).
    expect(b).toMatch(/HERMES_HOME: \/opt\/data\/hermes/);
    expect(b).toMatch(/OPENCODE_CONFIG: \/opt\/data\/opencode\/opencode\.jsonc/);
    expect(b).toMatch(/XDG_CONFIG_HOME: \/opt\/data\/opencode\/config/);
    expect(b).toMatch(/XDG_DATA_HOME: \/opt\/data\/opencode\/data/);
    expect(b).toMatch(/XDG_STATE_HOME: \/opt\/data\/opencode\/state/);
    expect(b).toMatch(/XDG_CACHE_HOME: \/opt\/data\/opencode\/cache/);
  });

  test('agent depends on ollama and searxng, not nats', () => {
    expect(agentBlock()).toMatch(/depends_on:\s*\n\s+ollama:\s*\n\s+condition: service_healthy\s*\n\s+searxng:/);
    expect(composeText()).not.toMatch(/nats:/);
  });

  test('healthcheck probes the harness gateway tcp port 8181 (never 8642)', () => {
    // The tcp probe lives in the x-agent-healthcheck anchor the agent service
    // aliases, so assert at whole-file level.
    const c = composeText();
    expect(c).toMatch(/echo > \/dev\/tcp\/localhost\/8181/);
    expect(c).not.toMatch(/8642/);
  });

  test('agent env wires the BOB_HARNESS_* contract (dashboard-era keys gone)', () => {
    const b = agentBlock();
    expect(b).toMatch(/BOB_HARNESS_API_KEY: \$\{BOB_HARNESS_API_KEY:-\}/);
    expect(b).toMatch(/BOB_HARNESS_UI_PASSWORD: \$\{BOB_HARNESS_UI_PASSWORD:-\}/);
    expect(b).toMatch(/BOB_HARNESS_UI_USERNAME: \$\{BOB_HARNESS_UI_USERNAME:-admin\}/);
    expect(b).toMatch(/BOB_HARNESS_ROUTER_BASE_URL/);
    expect(b).toMatch(/BOB_HARNESS_ROUTER_MODEL/);
    expect(b).toMatch(/BOB_HARNESS_DATA_DIR: \/opt\/data\/bob-harness/);
    expect(b).toMatch(/BOB_HARNESS_WORKDIR: \/app\/projects/);
    expect(b).toMatch(/BOB_HARNESS_DISCORD_HOME_CHANNEL/);
    // No pre-rename HARNESS_* names may remain (renamed at task 23). The
    // lookbehind excludes the BOB_HARNESS_ prefix itself.
    expect(composeText()).not.toMatch(/(?<![A-Z_])HARNESS_/);
    expect(composeText()).not.toMatch(/HERMES_DASHBOARD/);
    expect(composeText()).not.toMatch(/HERMES_API_TIMEOUT/);
  });

  test('bootstrap execs the bob-harness long-runner (cross-file contract with the compose command)', () => {
    // compose's command: ["/app/scripts/bootstrap.sh"] only makes sense for
    // the bootstrap whose final act is the bob-harness long-runner exec.
    expect(fs.readFileSync(path.join(ROOT, 'src/scripts/bootstrap.sh'), 'utf8'))
      .toMatch(/exec \/opt\/bob-harness-venv\/bin\/python -m bob_harness\.supervisor/);
  });
});

// Runtime tests against the real stack — executed in Task 9 with DOCKER_TESTS=1.
describe('running stack (DOCKER_TESTS=1 only)', () => {
  const maybe = dockerAvailable ? describe : describe.skip;

  maybe('single-container runtime', () => {
    test('agent container becomes healthy', () => {
      // Poll ~130s: start_period alone is 120s (bootstrap provisions three
      // profiles before the gateway listens), so a 12x5s window spuriously
      // failed on any first boot in the 60-120s band (Task 4 quality review).
      for (let i = 0; i < 26; i++) {
        let s: string;
        try {
          s = require('child_process').execSync(
            'docker inspect --format "{{.State.Health.Status}}" bob-the-agent',
            { encoding: 'utf8', stdio: 'pipe' }).trim();
        } catch {
          throw new Error('bob-the-agent container not found — did the stack come up?');
        }
        if (s === 'healthy') return;
        require('child_process').execSync('sleep 5');
      }
      throw new Error('bob-the-agent never became healthy within ~130s (start_period is 120s)');
    }, 300_000);

    test('harness gateway port 8181 reachable from host', () => {
      require('child_process').execSync('bash -c "echo > /dev/tcp/localhost/8181"');
    });

    test('profiles researcher/simple provisioned under the dedicated hermes folder', () => {
      const out = require('child_process').execSync(
        'docker exec bob-the-agent ls /opt/data/hermes/profiles', { encoding: 'utf8' });
      expect(out).toMatch(/researcher/);
      expect(out).toMatch(/simple/);
    });

    test('/opt/data carries the dedicated per-agent folders (task 23 split)', () => {
      const out = require('child_process').execSync(
        'docker exec bob-the-agent ls /opt/data', { encoding: 'utf8' });
      expect(out).toMatch(/bob-harness/);
      expect(out).toMatch(/hermes/);
      expect(out).toMatch(/opencode/);
      // Pre-rename scattered layout must not be recreated.
      expect(out).not.toMatch(/profiles/);
      expect(out).not.toMatch(/\bharness\b/);
    });

    testLive('in-process delegation smoke test (gateway multiplexes while -p simple runs)', () => {
      // Deterministic assertion for a persisted test: the one-shot run exits 0
      // and returns non-empty output. The strict "pong" word check stays in the
      // manual Task 9 Step 4 gate — LLM replies are inherently non-deterministic.
      // 900s (Task 9): the default qwen3.5:2b-q4_K_M runs on the ollama
      // container with CPU-only inference — a single one-shot with thinking
      // took ~11 minutes on the Task 9 host, far above the previous 300s.
      const out = require('child_process').execSync(
        'docker exec bob-the-agent hermes -p simple chat --oneshot -q "Reply with the single word: pong"',
        { encoding: 'utf8', timeout: 900_000, stdio: 'pipe' });
      expect(out.trim().length).toBeGreaterThan(0);
    }, 930_000); // jest headroom above execSync's 900s so a hung docker exec
                 // surfaces execSync's clearer timeout error, not jest's
  });
});
