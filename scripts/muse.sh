#!/usr/bin/env bash
# start / stop / status for the polling daemon. login and check stay in the foreground.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"
PIDFILE="${MUSE_PIDFILE:-$ROOT/var/muse.pid}"
OUT="$ROOT/var/logs/stdout.log"
READY="已就绪，可以去 Teams 频道认领身份了"
DENIED="无法读取频道消息"

usage() {
  cat <<'EOF'
用法: scripts/muse.sh <命令>

  setup 完成后：
    login       设备码登录，并用 Graph /me 验活
    teams       列出团队和频道编号
    start       后台轮询（约每 15 秒）
    discord     Discord Gateway 模式（需已配置 discord_token）
    discord-apply  从环境变量写入 Discord 配置（不打印密钥）
    discord-list   列出服务器和频道名称，供人类选择
    discord-authors 列出频道最近发言的人，供写入 owners
    stop        停止后台轮询
    status      查看是否在运行
    foreground  前台运行，日志直接打在终端
    check       再跑一遍本地自检
    inbox       查看本机待处理事件，--ack ID 确认已处理
    roster      查看本频道的 role 名册
    task        拆分、派发、接单、进度、阻塞、互助、回报、拒绝、审核、交付、关闭
                成品默认 task deliver --new；卡壳和回报默认新开频道消息
    send        --reply 根消息 或 --new，可 --mention id:名字
    channels    list / add / remove 频道
    role        list，或 assign <用户|显示名> <role> [--specialty 专长]
    resync      回补停机期间的消息，--since 30m 表示向前 30 分钟
    debug-message <消息 id> [--thread <根消息 id>]
                打印 mentions、解析出的标记和判定，不发消息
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
  [[ -n "$pid" && -r "/proc/$pid/cmdline" ]] || return 1
  local cmdline
  cmdline="$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)"
  [[ "$cmdline" == *muse_swarm* ]]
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
  inbox|roster|task|send|channels|role|resync|debug-message)
    need_venv
    exec "$PY" -u -m muse_swarm "$@"
    ;;
  foreground|run)
    need_venv
    exec "$PY" -u -m muse_swarm run
    ;;
  discord|discord-apply|discord-list|discord-authors)
    need_venv
    exec "$PY" -m muse_swarm "$cmd" "${@:2}"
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
    nohup setsid "$PY" -u -m muse_swarm run >>"$OUT" 2>&1 </dev/null &
    echo $! >"$PIDFILE"
    for _ in $(seq 1 40); do
      awk -v mark="$mark" -v ready="$READY" -v denied="$DENIED" '
        $0 == mark { seen = 1; found = 0; next }
        seen && index($0, ready) { found = 1 }
        seen && index($0, denied) { denied_hit = 1 }
        END { if (found) exit 0; if (denied_hit) exit 2; exit 1 }
      ' "$OUT" && status=0 || status=$?
      if [[ "$status" -eq 0 ]]; then
        echo "$READY"
        exit 0
      fi
      if [[ "$status" -eq 2 ]]; then
        echo "$DENIED。请检查管理员同意和团队成员身份。" >&2
        exit 1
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
