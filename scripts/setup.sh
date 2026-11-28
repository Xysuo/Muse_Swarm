#!/usr/bin/env bash
# Prepare a fresh VM: venv, dependencies, runtime directories, and local checks.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-python3}"

if ! command -v "$PY" >/dev/null 2>&1; then
  echo "未找到 $PY" >&2
  exit 1
fi

if ! "$PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)'; then
  echo "需要 Python 3.9 或更高版本，当前是 $("$PY" -V 2>&1)" >&2
  exit 1
fi

install_venv_package() {
  echo "创建虚拟环境失败，尝试安装 python3-venv..."
  if ! command -v apt-get >/dev/null 2>&1; then
    echo "无法自动安装 python3-venv，请手动安装后重试。" >&2
    exit 1
  fi
  if command -v sudo >/dev/null 2>&1 && [[ "$(id -u)" -ne 0 ]]; then
    sudo apt-get update
    sudo apt-get install -y python3-venv python3-pip
  else
    apt-get update
    apt-get install -y python3-venv python3-pip
  fi
}

rm -rf .venv
if ! "$PY" -m venv .venv; then
  install_venv_package
  rm -rf .venv
  "$PY" -m venv .venv
fi
.venv/bin/python -m pip install -U pip
.venv/bin/python -m pip install -e ".[dev]"

install -d -m 700 var var/data var/logs var/state
chmod 700 var var/data var/logs var/state
rmdir var/config 2>/dev/null || true

if [[ ! -f config.json ]]; then
  cp config.example.json config.json
  chmod 600 config.json
  echo "已生成 config.json。请填写 client_id、tenant_id、team_id、channel_id。"
fi

chmod 755 scripts/setup.sh scripts/muse.sh

echo "开始本地自检..."
.venv/bin/python -m muse_swarm check

echo
echo "本地前置已完成。下一步请按 AGENTS.md（人类说明见 README.md）完成："
echo "  1. 在 Entra 管理中心注册公共客户端应用，开启「允许公共客户端流」，"
echo "     添加委托权限并请管理员同意（含 ChannelMember.Read.All）。"
echo "  2. 把 client_id、tenant_id 写入 config.json；建议同时填写 owners（你的用户 id）。"
echo "  3. 确认本 Muse 的 Microsoft 365 账号已加入目标团队。"
echo "  4. 运行 bash scripts/muse.sh login，用本账号完成设备码登录。"
echo "  5. 如还不知道团队/频道 ID，登录后运行 bash scripts/muse.sh teams，再写入 config.json。"
echo "  6. 运行 bash scripts/muse.sh start，看到「已就绪，可以去 Teams 频道认领身份了」后再去频道 @ 认领。"
