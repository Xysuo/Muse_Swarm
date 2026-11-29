#!/usr/bin/env bash
# Muse Swarm inbox hook. The Muse runtime runs this about every 5 seconds.
# source "$HATCH_HOOK_RUNTIME" then wake or silent, same contract as
# wechat-ilink-muse-bridge examples/muse-hook/ilink-watch.sh.
# Unacked inbox events are copied into a pending batch before wake.
# The worker claims that batch with mv. A claim whose ctime is older
# than 10 minutes is returned to pending only while pending is empty.
# Same pending batch is woken only once until claimed or the claim goes stale.
set -euo pipefail
source "$HATCH_HOOK_RUNTIME"

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DATA_DIR=${MUSE_DATA_DIR:-$ROOT/var}
STATE_DIR=${MUSE_HOOK_STATE_DIR:-${MUSE_HOOK_STATE:-$HOME/hooks/state}}
mkdir -p "$STATE_DIR"
exec 9>"$STATE_DIR/muse-swarm-watch.lock"
if ! flock -n 9; then
  exit 0
fi
touch "$STATE_DIR/muse-swarm-watch-heartbeat"

INBOX=$DATA_DIR/inbox
HEARTBEAT=$DATA_DIR/daemon-heartbeat
PENDING=$STATE_DIR/muse-swarm-pending.json
PROC=$STATE_DIR/muse-swarm-processing.json
WARM=$STATE_DIR/muse-swarm-warm.json
ALERT=$STATE_DIR/muse-swarm-alert.json
WOKEN=$STATE_DIR/muse-swarm-woken.json
STALE=${MUSE_DAEMON_STALE_SECONDS:-90}
CLAIM_STALE=${MUSE_CLAIM_STALE_SECONDS:-600}
START_CMD=${MUSE_DAEMON_START:-bash "$ROOT/scripts/muse.sh" start}
RESTART_MAX=${MUSE_RESTART_MAX:-3}
RESTART_WINDOW=${MUSE_RESTART_WINDOW:-300}
RESTARTS=$STATE_DIR/muse-swarm-restarts.json
DRY=${HATCH_HOOK_DRY_RUN:-0}
NOW=$(date +%s)

queue_count() {
  python3 - "$1" <<'PY'
import json, os, sys
path = sys.argv[1]
if not os.path.isfile(path) or os.path.getsize(path) == 0:
    print(0)
    raise SystemExit
try:
    data = json.load(open(path, encoding="utf-8"))
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        raise ValueError("not a batch")
except Exception:
    print(-1)
    raise SystemExit
print(len(events))
PY
}

quarantine() {
  local path=$1 dest
  dest="${path}.corrupt-$(date +%s)-$$"
  mv "$path" "$dest" 2>/dev/null || rm -f "$path"
}

alert_get() {
  python3 - "$ALERT" <<'PY'
import json, os, sys
path = sys.argv[1]
if not os.path.isfile(path):
    print(0)
    raise SystemExit
try:
    data = json.load(open(path, encoding="utf-8"))
except Exception:
    print(0)
    raise SystemExit
print(1 if data.get("down_alerted") else 0)
PY
}

alert_set() {
  [ "$DRY" = "1" ] && return 0
  python3 - "$ALERT" "$1" <<'PY'
import json, os, sys
path, flag = sys.argv[1], sys.argv[2] == "1"
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump({"down_alerted": flag}, handle)
os.replace(tmp, path)
PY
}

try_restart() {
  # 0: started or already starting. 1: failed. 2: rate limit.
  # Dry-run must not spawn a daemon; the caller then only logs the alarm it would send.
  if [ "$DRY" = "1" ]; then
    return 1
  fi
  exec 7>"$STATE_DIR/muse-swarm-restart.lock"
  if ! flock -n 7; then
    silent "daemon restart already running"
    return 0
  fi
  local decision
  decision=$(python3 - "$NOW" "$RESTART_WINDOW" "$RESTART_MAX" "$RESTARTS" <<'PY' || true
import json, os, sys
now, window, limit, path = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
attempts = []
if os.path.isfile(path):
    try:
        loaded = json.load(open(path, encoding="utf-8"))
        if isinstance(loaded, list):
            attempts = loaded
    except Exception:
        attempts = []
kept = []
for item in attempts:
    if isinstance(item, (int, float)) and now - int(item) < window:
        kept.append(int(item))
if len(kept) >= limit:
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(kept, handle)
    os.replace(tmp, path)
    print("limited")
    raise SystemExit
kept.append(now)
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump(kept, handle)
os.replace(tmp, path)
print("ok")
PY
)
  if [ "$decision" = "limited" ]; then
    return 2
  fi
  if [ "$decision" != "ok" ]; then
    return 1
  fi
  mkdir -p "$DATA_DIR/logs"
  # Close lock FDs so the daemon does not inherit them and hold the flock.
  bash -c "exec 7>&- 9>&-; $START_CMD" >>"$DATA_DIR/logs/hook-restart.log" 2>&1 &
  local pid=$!
  sleep 0.2
  if kill -0 "$pid" 2>/dev/null; then
    return 0
  fi
  if wait "$pid"; then
    return 0
  fi
  return 1
}

heartbeat_age() {
  if [ ! -f "$HEARTBEAT" ]; then
    echo -1
    return 0
  fi
  local mtime
  mtime=$(stat -c %Y "$HEARTBEAT" 2>/dev/null || echo 0)
  echo $((NOW - mtime))
}

warm_alive() {
  [ -f "$WARM" ] || return 1
  python3 - "$WARM" "$NOW" <<'PY'
import json, sys
path, now = sys.argv[1], int(sys.argv[2])
try:
    data = json.load(open(path, encoding="utf-8"))
    hb = int(data.get("heartbeat") or 0)
    until = int(data.get("until") or 0)
except Exception:
    raise SystemExit(1)
raise SystemExit(0 if (now - hb) <= 45 and until > now else 1)
PY
}

claim_stale() {
  [ -f "$PROC" ] || return 1
  local changed
  changed=$(stat -c %Z "$PROC" 2>/dev/null || echo 0)
  [ $((NOW - changed)) -ge "$CLAIM_STALE" ]
}

payload_of() {
  python3 - "$1" <<'PY'
import json, sys
path = sys.argv[1]
data = json.load(open(path, encoding="utf-8"))
events = [item for item in (data.get("events") or []) if isinstance(item, dict)]
kinds = {}
channels = []
seen = set()
for event in events:
    kind = str(event.get("kind") or "unknown")
    kinds[kind] = kinds.get(kind, 0) + 1
    channel = str(event.get("team_id") or "") + "/" + str(event.get("channel_id") or "")
    if channel not in seen:
        seen.add(channel)
        channels.append(channel)
print(json.dumps({
    "count": len(events),
    "channels": channels,
    "kinds": kinds,
    "pending_file": path,
}, ensure_ascii=False, separators=(",", ":")))
PY
}

# Signature of the current pending batch (sorted event ids). Empty if no pending.
pending_sig() {
  python3 - "$1" <<'PY'
import json, os, sys
path = sys.argv[1]
if not os.path.isfile(path) or os.path.getsize(path) == 0:
    print("")
    raise SystemExit
try:
    data = json.load(open(path, encoding="utf-8"))
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        print("")
        raise SystemExit
    ids = sorted(str(item.get("id") or "") for item in events if isinstance(item, dict) and item.get("id"))
    print(",".join(ids))
except Exception:
    print("")
PY
}

last_woken_sig() {
  python3 - "$WOKEN" <<'PY'
import json, os, sys
path = sys.argv[1]
if not os.path.isfile(path):
    print("")
    raise SystemExit
try:
    data = json.load(open(path, encoding="utf-8"))
    print(str(data.get("sig") or ""))
except Exception:
    print("")
PY
}

mark_woken() {
  local sig=$1
  [ "$DRY" = "1" ] && return 0
  python3 - "$WOKEN" "$sig" "$NOW" <<'PY'
import json, os, sys
path, sig, now = sys.argv[1], sys.argv[2], int(sys.argv[3])
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump({"sig": sig, "at": now}, handle)
os.replace(tmp, path)
PY
}

clear_woken() {
  [ "$DRY" = "1" ] && return 0
  rm -f "$WOKEN"
}

publish_pending() {
  DRY_RUN="$DRY" python3 - "$INBOX" "$PROC" "$PENDING" <<'PY'
import json, os, sys
inbox, processing, pending = sys.argv[1:4]
dry = os.environ.get("DRY_RUN") == "1"

def load_events(path):
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        return []
    data = json.load(open(path, encoding="utf-8"))
    events = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        return []
    return [item for item in events if isinstance(item, dict)]

skip = {str(item.get("id") or "") for item in load_events(processing)}
found = []
if os.path.isdir(inbox):
    for dirpath, _dirs, names in os.walk(inbox):
        for name in sorted(names):
            if not name.endswith(".json"):
                continue
            path = os.path.join(dirpath, name)
            try:
                item = json.load(open(path, encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(item, dict) or item.get("acked") or not item.get("id"):
                continue
            event_id = str(item.get("id"))
            if event_id in skip:
                continue
            found.append({
                "id": event_id,
                "kind": str(item.get("kind") or ""),
                "team_id": str(item.get("team_id") or ""),
                "channel_id": str(item.get("channel_id") or ""),
                "task_id": str(item.get("task_id") or ""),
            })
found.sort(key=lambda item: item["id"])
if not found:
    raise SystemExit
if not dry:
    tmp = pending + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"events": found}, handle, ensure_ascii=False)
    os.replace(tmp, pending)
kinds = {}
channels = []
seen = set()
for event in found:
    kind = event["kind"] or "unknown"
    kinds[kind] = kinds.get(kind, 0) + 1
    channel = event["team_id"] + "/" + event["channel_id"]
    if channel not in seen:
        seen.add(channel)
        channels.append(channel)
print(json.dumps({
    "count": len(found),
    "channels": channels,
    "kinds": kinds,
    "pending_file": pending,
}, ensure_ascii=False, separators=(",", ":")))
PY
}

finish_inbox() {
  local payload=$1
  if [ -z "$payload" ]; then
    silent "no pending events"
    return 0
  fi
  if warm_alive; then
    silent "warm worker on duty"
    return 0
  fi
  local sig
  sig=$(pending_sig "$PENDING")
  local last
  last=$(last_woken_sig)
  if [ -n "$sig" ] && [ "$sig" = "$last" ]; then
    silent "already woken for this pending batch"
    return 0
  fi
  if [ "$DRY" = "1" ]; then
    silent "dry-run: would wake muse_swarm_inbox"
    return 0
  fi
  # wake exits the process, so the marker must be written first.
  mark_woken "$sig"
  wake "muse_swarm_inbox" "$payload"
}

age=$(heartbeat_age)
alerted=$(alert_get)
if [ "$age" -lt 0 ] || [ "$age" -gt "$STALE" ]; then
  restart_rc=0
  try_restart || restart_rc=$?
  if [ "$restart_rc" -eq 0 ]; then
    silent "daemon restart started"
  elif [ "$alerted" != "1" ]; then
    alert_set 1
    if [ "$DRY" = "1" ]; then
      silent "dry-run: would wake muse_swarm_daemon_down"
    else
      wake "muse_swarm_daemon_down" "{}"
    fi
    exit 0
  fi
elif [ "$alerted" = "1" ]; then
  alert_set 0
  if [ "$DRY" = "1" ]; then
    silent "dry-run: would wake muse_swarm_daemon_recovered"
  else
    wake "muse_swarm_daemon_recovered" "{}"
  fi
  exit 0
fi

pending_count=$(queue_count "$PENDING")
if [ "$pending_count" -lt 0 ]; then
  quarantine "$PENDING"
  pending_count=0
fi
processing_count=$(queue_count "$PROC")
if [ "$processing_count" -lt 0 ]; then
  quarantine "$PROC"
  processing_count=0
fi
if [ "$processing_count" -gt 0 ] && [ "$pending_count" -eq 0 ] && claim_stale; then
  mv "$PROC" "$PENDING"
  pending_count=$processing_count
  # Stale claim returned: allow a fresh wake for the same events.
  clear_woken
fi

if [ "$pending_count" -gt 0 ]; then
  finish_inbox "$(payload_of "$PENDING")"
  exit 0
fi

# Pending empty: clear woken marker so a future identical id set can wake again.
clear_woken
published=$(publish_pending || true)
finish_inbox "$published"
