#!/usr/bin/env bash
# Human-facing helper for batch-creating Discord bots for Muse_Swarm.
# Discord has no public API to create applications. This script generates
# the checklist, invite-link templates, and a token-collection template.
# The human still creates each app in the Developer Portal.
set -euo pipefail

COUNT="${1:-}"
PREFIX="${2:-Muse}"
GUILD_ID="${3:-}"

if [[ -z "$COUNT" || ! "$COUNT" =~ ^[0-9]+$ || "$COUNT" -lt 1 ]]; then
  cat <<'USAGE' >&2
用法: scripts/discord-batch-apps.sh <数量> [名称前缀] [服务器ID]

示例:
  scripts/discord-batch-apps.sh 5 Muse
  scripts/discord-batch-apps.sh 3 Swarm 123456789012345678

输出:
  - 批量创建步骤清单
  - 邀请链接模板（填入 client_id 后可用）
  - token 收集模板（建好后填，再交给各 Muse）
USAGE
  exit 1
fi

OUT="discord-batch-${COUNT}.md"
{
  echo "# Discord Bot 批量创建清单（${COUNT} 个）"
  echo
  echo "Discord 没有公开 API 创建 Application，必须在开发者后台手动建。"
  echo "下面是减少重复点击的清单和模板。"
  echo
  echo "## 1. 打开开发者后台"
  echo
  echo "https://discord.com/developers/applications"
  echo
  echo "## 2. 逐个创建（建议开多个标签页并行）"
  echo
  echo "对每个名称重复："
  echo "1. New Application → 填名称 → Create"
  echo "2. 左侧 Bot → 确认已有 bot → 打开 **Message Content Intent**"
  echo "3. Reset Token → 复制 token（只显示一次）"
  echo "4. 左侧 OAuth2 → URL Generator → Scopes 勾选 \`bot\` → Permissions 勾选 Send Messages、Read Message History、Attach Files"
  echo "5. 复制生成的邀请链接，用它把 bot 拉进目标服务器"
  echo
  echo "## 3. 名称列表"
  echo
  for i in $(seq 1 "$COUNT"); do
    printf -- "- %s %d\n" "$PREFIX" "$i"
  done
  echo
  echo "## 4. 邀请链接模板"
  echo
  echo "把下面的 \`CLIENT_ID\` 换成各 bot 的 Application ID（General Information 页）："
  echo
  perms=68608  # Send Messages + Read Message History + Attach Files
  for i in $(seq 1 "$COUNT"); do
    name="${PREFIX} ${i}"
    echo "- **${name}**: https://discord.com/oauth2/authorize?client_id=CLIENT_ID&scope=bot&permissions=${perms}"
  done
  echo
  echo "## 5. Token 收集模板"
  echo
  echo "建好后把 token 填在这里（不要提交到 git），再逐个交给对应 Muse："
  echo
  echo '```'
  for i in $(seq 1 "$COUNT"); do
    echo "MUSE_${i}_NAME=${PREFIX} ${i}"
    echo "MUSE_${i}_TOKEN="
    echo "MUSE_${i}_CLIENT_ID="
    echo
  done
  echo '```'
  echo
  echo "## 6. 交给 Muse"
  echo
  echo "每个 Muse 用自己的 token 运行："
  echo
  echo '```bash'
  echo 'export MUSE_DISCORD_TOKEN="..."'
  echo 'bash scripts/muse.sh discord-apply'
  echo 'bash scripts/muse.sh discord-list   # 选服务器和频道'
  echo 'bash scripts/muse.sh discord'
  echo '```'
  if [[ -n "$GUILD_ID" ]]; then
    echo
    echo "目标服务器 ID: ${GUILD_ID}"
  fi
} > "$OUT"

echo "已生成 $OUT"
echo "打开该文件，按清单在 https://discord.com/developers/applications 创建。"
