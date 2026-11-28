#!/usr/bin/env bash
# start / stop / status for the polling daemon. login and check stay in the foreground.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
PIDFILE="$ROOT/var/muse.pid"
OUT="$ROOT/var/logs/stdout.log"
READY="已就绪，可以去 Teams 频道认领身份了"

usage() {
  cat <<'EOF'
用法: scripts/muse.sh <命令>

  setup 完成后：
    login       设备码登录，并用 Graph /me 验活
    teams       列出团队和频道编号
    start       后台轮询（约每 15 秒）
    stop        停止后台轮询
    status      查看是否在运行
    foreground  前台运行，日志直接打在终端
    check       再跑一遍本地自检
EOF
}

need_venv() {
  if [[ ! -x "$PY" ]]; then
    echo "未找到虚拟环境。请先运行 scripts/setup.sh" >&2
    exit 1
  fi
}

pid_alive() {
  local pid="$1"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

read_pid() {
  if [[ -f "$PIDFILE" ]]; then
    cat "$PIDFILE"
  fi
}

cmd="${1:-}"
case "$cmd" in
  login)
    need_venv
    exec "$PY" -u -m muse_swarm login
    ;;
  teams)
    need_venv
    exec "$PY" -u -m muse_swarm teams
    ;;
  check)
    need_venv
    exec "$PY" -u -m muse_swarm check
    ;;
  foreground|run)
    need_venv
    exec "$PY" -u -m muse_swarm run
    ;;
  start)
    need_venv
    install -d -m 700 var var/logs
    existing="$(read_pid || true)"
    if pid_alive "$existing"; then
      echo "已在运行，pid=$existing"
      exit 0
    fi
    rm -f "$PIDFILE"
    mark="----- start $(date -Is) -----"
    echo "$mark" >>"$OUT"
    "$PY" -u -m muse_swarm run >>"$OUT" 2>&1 &
    echo $! >"$PIDFILE"
    for _ in $(seq 1 40); do
      if awk -v mark="$mark" -v ready="$READY" '
        $0 == mark { seen = 1; found = 0; next }
        seen && index($0, ready) { found = 1 }
        END { exit(found ? 0 : 1) }
      ' "$OUT"; then
        echo "$READY"
        exit 0
      fi
      if ! pid_alive "$(read_pid)"; then
        echo "进程已退出。最近日志：" >&2
        tail -n 40 "$OUT" >&2 || true
        exit 1
      fi
      sleep 1
    done
    echo "启动超时。请查看 $OUT" >&2
    exit 1
    ;;
  stop)
    existing="$(read_pid || true)"
    if ! pid_alive "$existing"; then
      rm -f "$PIDFILE"
      echo "未在运行"
      exit 0
    fi
    kill "$existing"
    for _ in $(seq 1 20); do
      if ! pid_alive "$existing"; then
        rm -f "$PIDFILE"
        echo "已停止"
        exit 0
      fi
      sleep 0.5
    done
    kill -9 "$existing" 2>/dev/null || true
    rm -f "$PIDFILE"
    echo "已强制停止"
    ;;
  status)
    existing="$(read_pid || true)"
    if pid_alive "$existing"; then
      echo "运行中 pid=$existing"
    else
      echo "未运行"
    fi
    if [[ -f "$OUT" ]]; then
      echo "---- 最近日志 ----"
      tail -n 20 "$OUT"
    fi
    ;;
  *)
    usage
    exit 2
    ;;
esac
