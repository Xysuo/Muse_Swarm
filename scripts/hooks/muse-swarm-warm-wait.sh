#!/usr/bin/env bash
# After handling inbox events, stay warm so the next batch skips a cold start.
# Same contract as wechat-ilink-muse-bridge examples/muse-hook/ilink-warm-wait.sh.
# Prints exactly one line: NEW_MESSAGES, IDLE_TIMEOUT, or TOTAL_CAP.
# While muse-swarm-warm.json has a fresh heartbeat, muse-swarm-watch.sh
# will not wake a second worker.
set -uo pipefail

STATE_DIR=${MUSE_HOOK_STATE_DIR:-${MUSE_HOOK_STATE:-$HOME/hooks/state}}
WARM=$STATE_DIR/muse-swarm-warm.json
PENDING=$STATE_DIR/muse-swarm-pending.json
IDLE=${MUSE_WARM_IDLE:-86400}
TOTAL=${MUSE_WARM_TOTAL:-604800}
POLL=${MUSE_WARM_POLL:-5}
mkdir -p "$STATE_DIR"

now_s=$(date +%s)
since=$now_s
if [ -f "$WARM" ]; then
  prev=$(python3 - "$WARM" <<'PY'
import json, sys
try:
    value = json.load(open(sys.argv[1], encoding="utf-8")).get("since")
except Exception:
    value = ""
print("" if value is None else value)
PY
)
  [ -n "$prev" ] && since=$prev
fi
activity=$now_s
cap=$((since + TOTAL))
deadline=$((activity + IDLE))
[ "$deadline" -gt "$cap" ] && deadline=$cap

write_marker() {
  python3 - "$WARM" "$since" "$activity" "$cap" <<'PY' || true
import json, os, sys, time
path, since, activity, cap = sys.argv[1:5]
tmp = path + ".tmp"
with open(tmp, "w", encoding="utf-8") as handle:
    json.dump({
        "since": int(since),
        "activity": int(activity),
        "heartbeat": int(time.time()),
        "until": int(cap),
    }, handle)
os.replace(tmp, path)
PY
}
write_marker

pending_ready() {
  [ -s "$PENDING" ] || return 1
  python3 - "$PENDING" <<'PY'
import json, sys
try:
    data = json.load(open(sys.argv[1], encoding="utf-8"))
    events = data.get("events") if isinstance(data, dict) else None
    count = len(events) if isinstance(events, list) else 0
except Exception:
    count = 0
raise SystemExit(0 if count > 0 else 1)
PY
}

while :; do
  now=$(date +%s)
  if pending_ready; then
    echo NEW_MESSAGES
    exit 0
  fi
  if [ "$now" -ge "$deadline" ]; then
    rm -f "$WARM"
    if [ "$now" -ge "$cap" ]; then
      echo TOTAL_CAP
    else
      echo IDLE_TIMEOUT
    fi
    exit 0
  fi
  write_marker
  sleep "$POLL"
done
