#!/usr/bin/env bash
# collect-proof.sh — dump API / ledger / log / artifact proof for one
# long-running scenario session (task test-long-running-tasks, Chunk 5).
#
# Runs on the Docker HOST against the live `bob-the-agent` container.
#
# Usage: scripts/collect-proof.sh <scenario-name> <SID> [container-ui-capture-dir]
#   e.g. scripts/collect-proof.sh scenario-1 ABCDEFGH /tmp/ui-captures/s1
# Output: docs/tasks/proof/test-long-running-tasks/<scenario-name>/
#   api-session.json api-sessions.json api-status.json status-cli.txt
#   meta.json pipeline.json transcript.jsonl pipeline/*.md
#   runs-ledger.jsonl (rows tied to the session: --dir/<SID>, its agent refs)
#   runs-ledger-window.jsonl (every row since the session was created)
#   pipelines.jsonl router-ledger.jsonl bob-harness.log.txt docker-logs.txt
#   opencode-log.txt hermes-<profile>-agent.log.txt hermes-<profile>-errors.log.txt
#   coding:   project-tree.txt project-docs/*.md
#   research: results/*.md (+ results-path.txt)
#   ui-capture/ (when a capture dir is given) and summary.txt (DoD grep summary)
#
# Security: the API key is only used INSIDE the container (never on the host
# command line), no .env / env.* file is read, and every dumped text passes
# through `scrub`, which masks the values of the container's *KEY*/*TOKEN*/
# *SECRET*/*PASSWORD* env vars plus common token shapes. The script ends with
# a leak check of the whole output folder against those values.
set -euo pipefail

usage() { echo "usage: $0 <scenario-name> <SID> [container-ui-capture-dir]" >&2; exit 2; }
[ $# -ge 2 ] || usage
SCEN="$1"
SID="$2"
UI_DIR="${3:-}"
[[ "$SCEN" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "bad scenario name: $SCEN" >&2; exit 2; }
[[ "$SID" =~ ^[A-Z2-7]{8}$ ]] || { echo "bad SID: $SID" >&2; exit 2; }

cd "$(dirname "${BASH_SOURCE[0]}")/.."
C=bob-the-agent
D=/opt/data/bob-harness
SDIR="$D/sessions/$SID"
OUT="docs/tasks/proof/test-long-running-tasks/$SCEN"
mkdir -p "$OUT"

cx() { docker exec "$C" sh -c "$1"; }

# Container-side helper (python): scrub + ledger/log filters + DoD summary.
# Written to /tmp in the container once per run; never contains secrets.
read -r -d '' HELPER <<'PY' || true
import json, os, re, sys, glob
from datetime import datetime, timezone

SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD", re.I)
SHAPES = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"(?i)\b(x-api-key|api[_-]?key|access[_-]?token|auth[_-]?token|secret)(\"?\s*[:=]\s*\"?)[A-Za-z0-9._~+/=-]{16,}"),
]

def secret_values():
    vals = []
    for name, val in os.environ.items():
        if SECRET_NAME.search(name) and val and len(val) >= 8:
            vals.append((name, val))
    return sorted(vals, key=lambda nv: -len(nv[1]))

def scrub(text):
    for name, val in secret_values():
        text = text.replace(val, f"[REDACTED:{name}]")
    for pat in SHAPES:
        if pat.groups >= 2:
            text = pat.sub(lambda m: m.group(1) + m.group(2) + "[REDACTED]", text)
        else:
            text = pat.sub("[REDACTED]", text)
    return text

def parse_ts(raw):
    """ISO (Z / +00:00 / fractional) or 'YYYY-mm-dd HH:MM:SS,mmm' (container local)."""
    raw = str(raw or "").strip()
    if not raw:
        return None
    try:
        if re.match(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d", raw):
            return datetime.strptime(raw[:19], "%Y-%m-%d %H:%M:%S").astimezone()
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None

def rows(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield line, json.loads(line)
                except ValueError:
                    continue
    except OSError:
        return

def session_info(sid):
    sdir = f"/opt/data/bob-harness/sessions/{sid}"
    meta, pipe = {}, {}
    try:
        meta = json.load(open(f"{sdir}/meta.json", encoding="utf-8"))
    except (OSError, ValueError):
        pass
    try:
        pipe = json.load(open(f"{sdir}/pipeline.json", encoding="utf-8"))
    except (OSError, ValueError):
        pass
    refs = {str(v) for v in (meta.get("agents_refs") or {}).values() if v}
    for run in pipe.get("runs") or []:
        for ph in run.get("phases") or []:
            if ph.get("session_ref"):
                refs.add(str(ph["session_ref"]))
    return meta, pipe, refs

def log_lines(paths):
    for path in paths:
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                yield from fh
        except OSError:
            continue

def harness_logs():
    base = "/opt/data/bob-harness/logs/bob-harness.log"
    rotated = sorted(glob.glob(base + ".*"), key=lambda p: -int(p.rsplit(".", 1)[1]) if p.rsplit(".", 1)[1].isdigit() else 0)
    return rotated + [base]

def main():
    mode, sid = sys.argv[1], sys.argv[2]
    if mode == "scrub":
        sys.stdout.write(scrub(sys.stdin.read()))
        return
    if mode == "leakcheck":  # stdin: file content; prints the count of secret hits only
        data = sys.stdin.read()
        print(sum(data.count(v) for _, v in secret_values()))
        return
    meta, pipe, refs = session_info(sid)
    created = parse_ts(meta.get("created")) or datetime.now(timezone.utc)
    if mode == "created":
        print(created.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    elif mode == "runs":
        window = sys.argv[3] == "window"
        for line, row in rows("/opt/data/bob-harness/runs_ledger.jsonl"):
            ts = parse_ts(row.get("ts"))
            if ts is None or ts < created:
                continue
            argv = " ".join(map(str, row.get("argv_redacted") or []))
            tied = (f"/{sid}" in argv) or (str(row.get("session_ref") or "") in refs) or any(r in argv for r in refs)
            if window or tied:
                print(scrub(line))
    elif mode == "pipelines":
        for line, row in rows("/opt/data/bob-harness/state/pipelines.jsonl"):
            if row.get("session_id") == sid or sid in line:
                print(scrub(line))
    elif mode == "router":
        for line, row in rows("/opt/data/bob-harness/state/router_ledger.jsonl"):
            if row.get("session_id") == sid:
                print(scrub(line))
    elif mode == "harnesslog":
        for line in log_lines(harness_logs()):
            if sid in line:
                sys.stdout.write(scrub(line))
    elif mode == "opencode":
        path = "/opt/data/opencode/data/opencode/log/opencode.log"
        keys = refs | {f"bob-harness-sessions/{sid}"}
        runs, window = set(), []
        for line in log_lines([path]):
            m = re.match(r"timestamp=(\S+)", line)
            ts = parse_ts(m.group(1)) if m else None
            if ts is None or ts < created:
                continue
            window.append(line)
            if any(k in line for k in keys):
                r = re.search(r"\brun=(\S+)", line)
                if r:
                    runs.add(r.group(1))
        for line in window:
            r = re.search(r"\brun=(\S+)", line)
            if (r and r.group(1) in runs) or re.search(r"(?i)fall(ing)? ?back", line):
                sys.stdout.write(scrub(line))
    elif mode == "hermes":
        path = sys.argv[3]
        last = None
        for line in log_lines([path]):
            ts = parse_ts(line[:23])
            if ts is not None:
                last = ts
            if last is not None and last >= created:
                sys.stdout.write(scrub(line))
    elif mode == "summary":
        summary(sid, meta, pipe, refs, created)

def summary(sid, meta, pipe, refs, created):
    tied = []
    for _, row in rows("/opt/data/bob-harness/runs_ledger.jsonl"):
        ts = parse_ts(row.get("ts"))
        argv = " ".join(map(str, row.get("argv_redacted") or []))
        if ts and ts >= created and ((f"/{sid}" in argv) or str(row.get("session_ref") or "") in refs or any(r in argv for r in refs)):
            tied.append(row)
    def count(flag, val):
        n = 0
        for row in tied:
            a = [str(x) for x in row.get("argv_redacted") or []]
            n += sum(1 for i in range(len(a) - 1) if a[i] == flag and a[i + 1] == val)
        return n
    print(f"session {sid} created {meta.get('created')} state {meta.get('state')} refs {sorted(refs)}")
    print(f"runs_ledger rows tied to the session: {len(tied)} (non-zero exit: {sum(1 for r in tied if r.get('exit_code') not in (0, None))})")
    for flag, val in (("--agent", "plan"), ("--agent", "build"), ("--agent", "code-reviewer"), ("-p", "simple"), ("-p", "researcher")):
        print(f'  "{flag}", "{val}": {count(flag, val)}')
    print(f'  "--session" (opencode resume) rows: {sum(1 for r in tied if "--session" in (r.get("argv_redacted") or []))}')
    for run in pipe.get("runs") or []:
        phases = ", ".join(f"{p.get('name')}={p.get('status')}(a{p.get('attempts')},{p.get('duration_s')}s)" for p in run.get("phases") or [])
        print(f"pipeline {run.get('kind') or pipe.get('kind')} run {run.get('run')} follow_up={run.get('follow_up')} status={run.get('status')}: {phases}")
    status_ts, stepping, falling = [], 0, 0
    for line in log_lines(harness_logs()):
        if sid not in line:
            continue
        if f"session {sid} [status]" in line:
            ts = parse_ts(line[:23])
            if ts:
                status_ts.append(ts)
        if "stepping in" in line:
            stepping += 1
    gaps = [(b - a).total_seconds() for a, b in zip(status_ts, status_ts[1:])]
    print(f"[status] notes in bob-harness.log: {len(status_ts)}; max gap between consecutive notes: {max(gaps) if gaps else 0:.0f}s")
    if status_ts:
        print(f"  first {status_ts[0].isoformat()} last {status_ts[-1].isoformat()} span {(status_ts[-1] - status_ts[0]).total_seconds() / 60:.1f} min")
    print(f"'stepping in' lines for the session: {stepping}")
    for line in log_lines(["/opt/data/opencode/data/opencode/log/opencode.log"]):
        m = re.match(r"timestamp=(\S+)", line)
        ts = parse_ts(m.group(1)) if m else None
        if ts and ts >= created and re.search(r"(?i)falling back", line):
            falling += 1
    print(f"opencode 'falling back' lines since session created: {falling}")
    searx = 0
    for prof in ("simple", "researcher"):
        for line in log_lines([f"/opt/data/hermes/profiles/{prof}/logs/agent.log", f"/opt/data/hermes/profiles/{prof}/logs/errors.log"]):
            ts = parse_ts(line[:23])
            if ts and ts >= created and "SEARXNG_URL is not set" in line:
                searx += 1
    print(f"hermes 'SEARXNG_URL is not set' lines since session created: {searx}")

main()
PY

docker exec -i "$C" sh -c 'cat > /tmp/collect-proof-helper.py' <<<"$HELPER"
h() { docker exec -i "$C" python3 /tmp/collect-proof-helper.py "$@"; }
scrub() { h scrub "$SID"; }
api() {
  docker exec "$C" sh -c 'curl -fsS -H "X-API-Key: $BOB_HARNESS_API_KEY" "http://127.0.0.1:8181$0"' "$1"
}
api_post() {
  docker exec "$C" sh -c 'curl -fsS -X POST -H "Content-Type: application/json" -H "X-API-Key: $BOB_HARNESS_API_KEY" --data "$1" "http://127.0.0.1:8181$0"' "$1" "$2"
}
step() { echo "-- $*"; }
soft() { "$@" || echo "   (warning: '$1 ${2:-}' failed; continuing)" >&2; }

cx "test -d '$SDIR'" || { echo "no session dir $SDIR in $C" >&2; exit 1; }
CREATED="$(h created "$SID")"
echo "== collect-proof $SCEN $SID (created $CREATED) -> $OUT"

step "API: session / sessions / status"
soft api "/api/session/$SID?tail=500" | scrub >"$OUT/api-session.json"
soft api "/api/sessions" | scrub >"$OUT/api-sessions.json"
soft api_post "/api/chat" "{\"text\":\"/status\",\"session_id\":\"$SID\"}" | scrub >"$OUT/api-status.json"
soft docker exec "$C" bob-harness /status 2>&1 | scrub >"$OUT/status-cli.txt"

step "session files"
for f in meta.json pipeline.json transcript.jsonl; do
  if cx "test -f '$SDIR/$f'"; then cx "cat '$SDIR/$f'" | scrub >"$OUT/$f"; fi
done
if cx "test -d '$SDIR/pipeline'"; then
  mkdir -p "$OUT/pipeline"
  for f in $(cx "cd '$SDIR/pipeline' && ls"); do
    cx "cat '$SDIR/pipeline/$f'" | scrub >"$OUT/pipeline/$f"
  done
fi

step "ledgers"
h runs "$SID" tied >"$OUT/runs-ledger.jsonl"
h runs "$SID" window >"$OUT/runs-ledger-window.jsonl"
h pipelines "$SID" >"$OUT/pipelines.jsonl"
h router "$SID" >"$OUT/router-ledger.jsonl"

step "logs"
h harnesslog "$SID" >"$OUT/bob-harness.log.txt"
docker logs --since "$CREATED" "$C" 2>&1 | tail -1000 | scrub >"$OUT/docker-logs.txt"
h opencode "$SID" >"$OUT/opencode-log.txt"
for p in simple researcher; do
  for l in agent errors; do
    h hermes "$SID" "/opt/data/hermes/profiles/$p/logs/$l.log" | tail -3000 >"$OUT/hermes-$p-$l.log.txt"
  done
done

PROJ="/app/projects/bob-harness-sessions/$SID"
if cx "test -d '$PROJ'"; then
  step "coding project $PROJ"
  cx "cd '$PROJ' && find . -maxdepth 4 \( -name node_modules -o -name .git \) -prune -o -print | sort" >"$OUT/project-tree.txt"
  if cx "test -d '$PROJ/docs'"; then
    mkdir -p "$OUT/project-docs"
    for f in $(cx "cd '$PROJ/docs' && ls *.md 2>/dev/null || true"); do
      cx "cat '$PROJ/docs/$f'" | scrub >"$OUT/project-docs/$f"
    done
  fi
fi

RES="$(cx "ls -d /app/results/*/$SID 2>/dev/null || true")"
if [ -n "$RES" ]; then
  step "research results $RES"
  mkdir -p "$OUT/results"
  echo "$RES" >"$OUT/results-path.txt"
  for dir in $RES; do
    for f in $(cx "cd '$dir' && find . -type f -name '*.md' | sed 's|^\./||'"); do
      mkdir -p "$OUT/results/$(dirname "$f")"
      cx "cat '$dir/$f'" | scrub >"$OUT/results/$f"
    done
  done
fi

if [ -n "$UI_DIR" ] && cx "test -d '$UI_DIR'"; then
  step "ui-capture $UI_DIR"
  mkdir -p "$OUT/ui-capture"
  docker cp "$C:$UI_DIR/." "$OUT/ui-capture/" >/dev/null
fi

step "DoD summary"
h summary "$SID" | tee "$OUT/summary.txt"
if [ -f "$OUT/ui-capture/sse-events.jsonl" ]; then
  python3 -I - "$OUT/ui-capture/sse-events.jsonl" <<'PY' | tee -a "$OUT/summary.txt"
import json, sys
from datetime import datetime
ts = []
for line in open(sys.argv[1], encoding="utf-8"):
    try:
        e = json.loads(line)
    except ValueError:
        continue
    d = e.get("data")
    if e.get("event") == "reply.chunk" and isinstance(d, dict) and d.get("source") == "status":
        ts.append(datetime.fromisoformat(e["local_ts"]))
gaps = [(b - a).total_seconds() for a, b in zip(ts, ts[1:])]
print(f"[status] SSE events seen by ui-capture: {len(ts)}; max gap {max(gaps) if gaps else 0:.0f}s")
PY
fi

step "leak check"
leaks=0
while IFS= read -r -d '' f; do
  n="$(h leakcheck "$SID" <"$f")"
  if [ "$n" != "0" ]; then echo "   LEAK: $f ($n hits) — removing" >&2; rm -f "$f"; leaks=1; fi
done < <(find "$OUT" -type f ! -name '*.png' -print0)
[ "$leaks" = 0 ] && echo "   no secret values found in $OUT"
echo "== done: $OUT"
