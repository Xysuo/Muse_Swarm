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
  echo "已生成空的 config.json（权限 600）。不要让用户登录本机改这个文件；向人类索取编号后由 Muse 写入，做法见 AGENTS.md。"
fi

chmod 755 scripts/setup.sh scripts/muse.sh

echo "开始本地自检..."
.venv/bin/python -m muse_swarm check

echo
echo "本地前置已完成。下一步请按 AGENTS.md（人类说明见 README.md）继续："
echo "  1. 请人类在 Entra 管理中心注册公共客户端应用，开启「允许公共客户端流」，"
echo "     添加 7 项委托权限并请管理员同意（含 ChannelMember.Read.All），"
echo "     并把本 Muse 的 Microsoft 365 账号加入目标团队。"
echo "  2. 完成 Entra 设置后，用平台的安全输入向人类逐项索取编号（不必登录本机改文件）。"
echo "     先要 client_id、tenant_id，写入 config.json 后运行 bash scripts/muse.sh check，再 login。"
echo "     本项目是 public client + 设备码登录，永远不要向人类索取密码、client secret 或 token。"
echo "  3. 登录后运行 bash scripts/muse.sh teams，把团队/频道名称列给人类选，由 Muse 写入。"
echo "  4. owners 写入人类的 Azure AD 对象 ID（代码按对象 ID 精确匹配；teams 不会列出成员）。"
echo "  5. 运行 bash scripts/muse.sh start，看到「已就绪，可以去 Teams 频道认领身份了」后再请人类去频道 @ 认领。"
echo
echo "若改用 Discord：人类只在 Discord 开发者后台建 bot、开 Message Content Intent、复制 token、邀请进服务器。"
echo "  Muse 用安全输入收取后运行 bash scripts/muse.sh discord-apply 写入配置（不打印密钥），"
echo "  再 bash scripts/muse.sh discord-list 列出名称供选择，最后 bash scripts/muse.sh discord 启动。"
echo "  详见 AGENTS.md 的 Discord 通道一节。不要让用户登录本机改 config.json。"
