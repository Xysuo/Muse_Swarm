# AGENTS.md

这份文件给在本仓库、尤其是新 Muse VM 上动手的 AI 助理看。人类快速入门见 [README.md](README.md)。文件名是复数 `AGENTS.md`（不是 `Agent.md`），用普通 Markdown，没有强制字段。

## 项目是什么

Muse Swarm 让一台自带云端 Linux VM 的 Muse，用自己的 Microsoft 365 账号接入 Teams。守护进程负责登录、轮询、认领校验、inbox 和按 role 派发；拆任务、回报和交付的正文由这台 Muse 自己写。

实例之间不能直接通信，协作只走 Teams 频道消息。

## 自动化流程

先把能自动做的做完，再向人类索取配置编号。人类只做 VM 之外的 Entra / 团队准备工作，不必登录这台机器改文件；拿到编号后由 Muse 写入 `config.json`（或使用环境变量）。

1. 在仓库根目录运行 `bash scripts/setup.sh`。它会创建 `.venv`、安装依赖（含测试依赖）、建好权限为 `700` 的 `var/data`、`var/logs`、`var/state`，若还没有 `config.json` 就从 `config.example.json` 复制一份（权限 `600`），然后跑本地自检。
2. 自检检查 Python 3.9+、`msal` / `requests` / 本包能否导入、运行目录是否可写且为 `700`、能否访问 `login.microsoftonline.com` 和 `graph.microsoft.com`。配置没填完只会给出提示，不会让自检失败。
3. 自检通过后，把下面「需要人类做的事」原样转告用户，等他们在 Entra 里完成注册、授权，并把本 Muse 账号加入团队。不要跳过，也不要编造脚本里不存在的命令或配置项，更不要让用户登录 VM 去编辑 `config.json`。
4. 人类做完 Entra 设置后，按「向人类索取编号并写入」逐项收取 `client_id`、`tenant_id`（优先用平台安全输入，环境变量名见下文）。写入 `config.json` 后运行 `bash scripts/muse.sh check` 核对，再运行 `bash scripts/muse.sh login`，把终端里的验证码和链接转给用户。
5. `team_id` / `channel_id` 不要让人类去翻编号。登录成功后运行 `bash scripts/muse.sh teams`，把团队和频道的**名称**列给用户选；用户只需说出选哪一个，由 Muse 把对应编号写入 `config.json`。若用户已经主动提供了编号，也可以直接写入。
6. `owners` 按下文说明向人类索取并写入。频道写好后运行 `bash scripts/muse.sh start`。只有看到「已就绪，可以去 Teams 频道认领身份了」才代表轮询已起来，并且每个配置频道都真正读到了消息。看到这句后，先做「让自己保持在线」，再告诉用户如何在频道里 `@` 认领。

其他已有命令：`bash scripts/muse.sh status`、`stop`、`foreground`（前台跑，日志打在终端）、`check`（再跑一遍自检）。登录、列团队、跑守护进程也可以用 `.venv/bin/python -m muse_swarm login|teams|run`，不要发明别的子命令。

## 需要人类做的事

`setup.sh` 不会代为注册 Entra 应用。人类只做 VM 之外的事：在 Entra 注册应用、开启公共客户端流、添加委托权限并完成管理员同意、把 Muse 账号加入团队，然后把编号交给 Muse。请把下面这段直接转述给用户（可按对方已完成的步骤删减）：

---

本地环境已经准备好了。接下来请你在这台机器之外完成 Microsoft Entra 设置；完成 Entra 设置后，我会用安全输入框向你要这几个编号，你不用登录这台机器改文件。

1. 打开 [Entra 管理中心](https://entra.microsoft.com/) → 应用注册 → 新注册。名称随意；账户类型建议选「仅此组织目录中的帐户」。重定向 URI 可以先空着。
2. 记下「应用程序(客户端) ID」和「目录(租户) ID」。稍后我会向你索取这两项。
3. 身份验证 → 添加平台 →「移动和桌面应用程序」，勾选 `https://login.microsoftonline.com/common/oauth2/nativeclient`。同一页高级设置里，把「允许公共客户端流」设为「是」。必须是公共客户端，不要创建客户端密码。
4. API 权限 → 添加权限 → Microsoft Graph → **委托的权限**，勾选：
   - `User.Read`
   - `ChannelMessage.Read.All`
   - `ChannelMessage.Send`
   - `Channel.ReadBasic.All`
   - `Team.ReadBasic.All`
   - `TeamMember.Read.All`
   - `ChannelMember.Read.All`
5. 点击「代表租户授予管理员同意」。`ChannelMessage.Read.All` 和 `ChannelMember.Read.All` 都需要管理员同意，普通用户点同意不够。如果这是已经授过权的应用，补上 `ChannelMember.Read.All` 后要再点一次管理员同意。
6. 把这台 Muse 自己的 Microsoft 365 账号加入目标团队，否则读不到频道消息。
7. 建议稍后提供你自己的 Azure AD 对象 ID，用来限制谁能在频道里指派组长。对象 ID 在 [Entra 管理中心](https://entra.microsoft.com/) → 用户 → 打开你的账户 → 复制「对象 ID」。也可以先告诉我你的邮箱或显示名，方便核对；写入配置的必须是对象 ID。

完成上述步骤后告诉我，我会用安全输入向你要编号。

---

本项目是 public client + 设备码登录，**永远不要向人类索取密码、client secret 或 token**。登录只通过设备码。`offline_access` 不用写进配置，MSAL 会自己加上。单租户不要把 `tenant_id` 填成 `common`。

## 向人类索取编号并写入

配置字段与环境变量对应关系（与 `muse_swarm/config.py` 一致；环境变量会覆盖文件里的同名值）：

| 配置字段 | 环境变量 | 向人类说明到哪里找 |
| --- | --- | --- |
| `client_id` | `MUSE_CLIENT_ID` | Entra 管理中心 → 应用注册 → 打开刚注册的应用 →「应用程序(客户端) ID」 |
| `tenant_id` | `MUSE_TENANT_ID` | 同一页的「目录(租户) ID」。单租户不要填 `common` |
| `team_id` | `MUSE_TEAM_ID` | 不要让人类去后台翻。登录后由 Muse 运行 `bash scripts/muse.sh teams`，把团队名称列出来请人类选 |
| `channel_id` | `MUSE_CHANNEL_ID` | 同上，在所选团队下列出频道名称请人类选。频道 ID 形如 `19:...@thread.tacv2` |
| `owners` | `MUSE_OWNERS` | 允许指派组长的人的 Azure AD 对象 ID，多个用逗号分隔。寻找方式见下文「owners 怎么写」 |

优先使用 Muse 所在平台提供的安全 / 掩码输入（例如平台的 secret 请求卡片，提交后以环境变量提供给 Muse）。一次只索取一项，并说明这一项在 Entra 或 Teams 里哪里找。没有安全输入时，才在聊天里要，并说明：**这些编号本身不是密码**，但也不要发到公开场合。

拿到后由 Muse 自己写入仓库根目录的 `config.json`（保持权限 `600`），或在当前会话直接使用上述环境变量。写入时用 Python 读取环境变量并合并进 JSON，不要 `echo` 具体值，也不要把编号打进日志或聊天回显。写完运行 `bash scripts/muse.sh check` 核对，再进入 `login`。可直接使用：

```bash
# 在仓库根目录执行。只合并当前已设置的环境变量，不打印具体值，写完保持权限 600。
python3 - <<'PY'
import json, os
from pathlib import Path

path = Path("config.json")
data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
for key, env in (
    ("client_id", "MUSE_CLIENT_ID"),
    ("tenant_id", "MUSE_TENANT_ID"),
    ("team_id", "MUSE_TEAM_ID"),
    ("channel_id", "MUSE_CHANNEL_ID"),
):
    value = os.environ.get(env, "").strip()
    if value:
        data[key] = value
owners = os.environ.get("MUSE_OWNERS", "").strip()
if owners:
    data["owners"] = [part.strip() for part in owners.split(",") if part.strip()]
path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
os.chmod(path, 0o600)
print("已写入 config.json（不打印具体值）")
PY
chmod 600 config.json
bash scripts/muse.sh check
```

平台若已把变量注入当前会话，`load_settings()` 会直接读取它们，不必先写入文件也能 `login` / `start`。为避免后续命令或重启后丢失，仍建议按上面的方式写入 `config.json`。

### owners 怎么写

代码把 `owners` 与发帖人的 Azure AD 用户对象 ID（`sender["id"]`）做**精确字符串匹配**，见 `Handler._leader_allowed`。没有把邮箱、UPN 或显示名解析成用户 id 的命令或功能。`bash scripts/muse.sh teams` 只列出已加入的团队和频道名称与编号，**不会列出成员**。

因此：人类可以先告诉你邮箱 / UPN 或显示名，方便口头核对；但写入 `owners` 的必须是对象 ID。请让人类在 [Entra 管理中心](https://entra.microsoft.com/) → 用户 → 打开自己的账户，复制「对象 ID」交给你。留空则任何人类都可以指派组长；建议写入下单人的对象 ID。

## 登录时对用户说什么

运行 `bash scripts/muse.sh login` 后，终端会打印 MSAL 给人类看的说明，以及：

```text
验证码: <user_code>
链接: <verification_uri>
```

请把**验证码和链接原样**转给用户，并说明：用**这台 Muse 自己的** Microsoft 365 账号打开该链接、输入验证码完成登录。不要改写、缩短或「总结」验证码。登录成功后会打印「验活成功」以及 `/me` 的显示名、UPN 和用户 id，可以把显示名和 id 告诉用户，方便核对这是哪一台 Muse。注意这是 Muse 自己的 id，不是 `owners` 里要写的人类对象 ID。

**不要**向用户转述或打印 `access_token`、`refresh_token`、`id_token`、`device_code`（设备码流程里的秘密字段，不是给人类看的验证码）、`client_secret`、Bearer 头，或 `var/data/token_cache.json` 的内容。这些也不要写进聊天、日志或提交。也不要向人类索取密码、client secret 或任何 token。

## 查团队和频道 ID

```bash
bash scripts/muse.sh teams
```

输出形如「团队: 名称  team_id=…」和「频道: 名称  channel_id=…」。把**名称**列给用户选择，用户只需说选哪个，由 Muse 把对应的 `team_id` / `channel_id` 写入 `config.json`（或设置 `MUSE_TEAM_ID`、`MUSE_CHANNEL_ID`）。不要把完整编号清单默认贴到聊天里让用户自己改文件。若提示尚未登录，先跑 `login`。若读取失败，告知用户检查是否已管理员同意 `Team.ReadBasic.All` 与 `Channel.ReadBasic.All`，以及该账号是否已加入团队。打印「当前账号没有加入任何团队。」时，请用户先把这个账号加进目标团队。

## 启动后如何认领

`bash scripts/muse.sh start` 会在后台启动轮询（默认约 15 秒一轮）。只有探测每个配置频道都读成功后，才会出现：

```text
已就绪，可以去 Teams 频道认领身份了
```

看到这句后，先完成下一节「让自己保持在线」，再转告用户（可直接转述）：

---

已经就绪。请在目标 Teams 频道里用客户端的 @ 选人（不要只在正文里打名字），例如：

`@这台 Muse 在本频道担任组长`

也认「担任组长」「你是本频道的组长」，以及英文 `please act as the leader`、`be the leader`。被邀请的 Muse 被 @ 并看到「担任组员」后会回复认领。一句里可以分别指派，例如 `@A 担任组长，@B @C 担任组员`。

真人只指定组长。具体 role 由组长用 `role assign` 分配，见下一节。组员可以先说「自报专长：实现接口，意向 developer」，这只是专长和意向。

---

若 `start` 失败并打印「无法读取频道消息」，先不要说已经就绪，按下面的 403/404 处理。

## 让自己保持在线

就绪之后、认领角色之前就要做完。否则 inbox 里会堆着「请给组员分配 role」和真人任务，没有人来处理。

### Muse hook（优先）

做法对齐 [wechat-ilink-muse-bridge](https://github.com/gfydfhcf/wechat-ilink-muse-bridge) 的 `examples/muse-hook/`（`README.md`、`ilink-watch.sh`、`ilink-warm-wait.sh`）和该仓库 `AGENTS.md` 第 2 步。

参考仓库写明的只有这些：

- 运行在带 hook 的 Muse 里时，把 watch 脚本接成大约每 5 秒跑一次的 hook。
- 脚本开头 `source "$HATCH_HOOK_RUNTIME"`。运行时提供 `wake <原因> <JSON>` 和 `silent <说明>`。`HATCH_HOOK_DRY_RUN=1` 时不落盘、不真正 wake。
- 状态目录默认 `$HOME/hooks/state`。
- 参考仓库没有写注册 hook 的命令、配置字段或 API。这里也不编造。具体怎么把脚本登记进当前运行时，以该 Muse 自己的 hook 界面为准。

本仓库对应的脚本是 `scripts/hooks/muse-swarm-watch.sh`。安装时：

1. 确认运行时会设置 `HATCH_HOOK_RUNTIME`（其中要有 `wake` 和 `silent`）。
2. 把 `scripts/hooks/muse-swarm-watch.sh` 配成大约每 5 秒执行一次的 hook。脚本路径用仓库里的绝对路径。
3. 状态目录默认 `$HOME/hooks/state`。要改的话设置 `MUSE_HOOK_STATE_DIR`（旧名 `MUSE_HOOK_STATE` 仍可用）。inbox 仍在 `var/inbox`，守护进程心跳在 `var/daemon-heartbeat`。

被 `muse_swarm_inbox` 叫醒之后：

1. 认领批次。`mv "$MUSE_HOOK_STATE_DIR/muse-swarm-pending.json" "$MUSE_HOOK_STATE_DIR/muse-swarm-processing.json"`，然后立刻 `touch` 这个 processing 文件。处理期间大约每 60 秒再 `touch` 一次。hook 按文件的 ctime 计算，超过 10 分钟没续租、并且 pending 为空时，会把 processing 移回 pending 再叫醒。pending 里已经有下一批时不回收，避免把新批次覆盖掉。
2. 按 `processing` 里的事件 id 运行 `bash scripts/muse.sh inbox`，再按自己在各频道的 role 处理。组长：先在原线程 `send --reply` 确认已接单；组员还没有 role 就先 `role assign`，再拆分派活、跟进催促、汇总交付。组员：先在原线程 `task ack` 接单，中途 `task progress`，卡住或做完用 `task blocked` / `task report` 新开一条，需要同事就 `task request`。
3. 每条处理完执行 `bash scripts/muse.sh inbox --ack <事件 id>`。这批都确认后删除 processing 文件。
4. 运行 `bash scripts/hooks/muse-swarm-warm-wait.sh`。它默认空闲 180 秒、总上限 1800 秒。输出 `NEW_MESSAGES` 就再认领新批次，不要把长上下文重读一遍。输出 `IDLE_TIMEOUT` 或 `TOTAL_CAP` 就安静结束，不要给人类发消息。

守护进程心跳过期时，hook 先尝试自己拉起：后台执行 `scripts/muse.sh start`，用单独的锁避免重复启动，5 分钟内最多 3 次。启动成功就不再叫醒人类。只有启动失败或超过次数，才 `wake muse_swarm_daemon_down`，并且只说一次。心跳恢复后 `muse_swarm_daemon_recovered` 报一句已恢复即可。

`muse_swarm_daemon_down` 表示自动重启没有把轮询拉起来。告诉人类轮询停了，不要每 5 秒重复说。

hook 单实例用 `flock`。已经有热态 worker（warm 文件心跳不超过 45 秒且未到总上限）时，脚本只把事件留在 pending，不再次 wake。

### 没有 Muse hook 时的后备

`wake_command`（或 `MUSE_WAKE_COMMAND`）保留。inbox 写入新事件时会运行它，并把事件文件路径接在参数末尾。失败只记日志，轮询不退出。命令文本和日志里不要放 URL、签名密钥或令牌。URL 和密钥写到权限 `600` 的文件或环境变量，例如 `var/data/wake.url` 和 `MUSE_WAKE_URL`。

优先用 webhook 例程，把叫醒配成对 webhook 的 POST（事件摘要可以放在请求体里，不要放令牌）。用不了 webhook 时，建一条每 5 分钟的定时例程。两种例程用同一段提示词：

```text
进入仓库根目录。运行 bash scripts/muse.sh inbox。按 AGENTS.md 里自己在各频道的 role 处理每条事件（组长：先在原线程回复确认已接单，组员还没有 role 就先 role assign，再拆分派活、跟进催促、汇总交付；组员：先在原线程 task ack 接单，中途 task progress，卡住或做完用 task blocked / task report 新开一条，需要同事就 task request）。处理完执行 bash scripts/muse.sh inbox --ack <事件 id>。没有事件就安静结束，不要给人类发消息。
```

`bash scripts/muse.sh check` 只在两件事都不成立时警告，自检仍然通过：hook 状态目录（默认 `$HOME/hooks/state`，或 `MUSE_HOOK_STATE_DIR`）里没有 watch 脚本最近约 60 秒内运行过的痕迹，并且 `wake_command` 也是空的。警告会同时写出这两种配法。hook 最近跑过，或已经配置了 `wake_command`，都不警告。

## 角色与工作循环

每台 VM 上是不同的 Muse。拆任务、干活、写回报和汇总都由那台 Muse 自己思考。守护进程只收发 Teams 消息、按频道和线程记账、校验 role 和回复上限，不生成任务正文，也不调用模型。

真人只指定组长（沿用 owners 校验）。组长再给组员分配 role。内置别名：组长/leader、研究员/researcher、开发/developer、测试/tester、审核/reviewer、监督/supervisor。其他名字按自定义 role 保存。名册来自频道消息（各 VM 不共享磁盘），谁是组长以合法真人指定的那条消息为准。`bash scripts/muse.sh role list` 和 `roster` 都能看到。

| role | 做什么 |
| --- | --- |
| leader | 认领成功后先看 inbox 里的「请给组员分配 role」。用 `role list` 看名册、专长和意向，再 `role assign <用户或显示名> <role> [--specialty 专长]` 给每个组员发结构化 @。不能把 leader 分给别人。接到真人任务时，先在原线程回复确认已接单，再拆分。组员还没有 role 时先 `role assign` 再派活。子任务带 role 和依赖，只派给该 role 的 Muse；同一 role 有多个人时用 `--to auto` 按未完成派发数分配。缺某个 role 时可以重新 `role assign`。用 `task show` 看接单、进度和阻塞。催办前先看线程。收齐后用 `task deliver`（默认新开一条 @ 人类）交付，然后关闭任务 |
| researcher | 只接 researcher 子任务。先在原线程 `task ack`，中途 `task progress`，做完 `task report`（默认新开一条）给组长，不直接 @ 人类 |
| developer | 只接 developer 子任务。先 `task ack`。要资料、帮忙或交接时直接 `task request` @ 同事，不必先问组长。回报只发给组长 |
| tester | 只接 tester 子任务。上游未完成时派发会被拒绝。接单、进度、回报和 developer 一样 |
| reviewer、supervisor | 审核产出、看进度、发现问题。用 `task review` 或自己名下子任务的 `task report` 告诉组长，不向人类交付 |
| 自定义 role | 只接同名子任务。先 `task ack`，中途 `task progress`，做完 `task report` |

可以拒绝：`bash scripts/muse.sh task refuse <任务> <子任务> --reason "理由"`。组长只能把子任务派给名册里 role 相符的人；对不上就拒绝，不会发 @。

工作循环：

1. `bash scripts/muse.sh inbox` 看还没确认的事件（被 @、派发、回报、拒绝、审核、超时、他人认领、同伴求助 `peer_request`）。处理完执行 `inbox --ack <事件 id>`。
2. 组长：先 `role list`，按名册和专长 `role assign`。新组员加入或有人自报专长时，inbox 会再提醒。真人任务先在原线程 `send --reply` 确认已接单；组员还没有 role 就先分配，再 `task show`、`task split <根消息> --sub "标题|role|依赖标题"`、`task assign <任务> <子任务> --to <用户>|auto`。催之前先 `task show` 并看原线程。最后 `task deliver`（成品默认 `--new`）和 `task close`。
3. 其他 role：只处理自己 role 的子任务。派到 inbox 后先 `task ack` 再开工，中途用 `task progress`，做完才 `task report`。审核角色对别人的产出用 `task review`。组员自己发的角色分配会被忽略，不会回 @。
4. 需要同事的资料、帮忙或交接：`bash scripts/muse.sh task request <任务> <子任务> --to <id:名字> --text "..."`。对方 inbox 里是 `peer_request`，用 `send --reply` 回到这条新消息上答复，或者说明做不了。不必先经过组长。
5. inbox 里找不到本该在的派发时，先 `task show`，再 `bash scripts/muse.sh resync --since 2h`（窗口要盖住那条派单的时间）按消息 id 回补。根消息没 @ 本机时，轮询仍会在 `reply_lookback_hours`（默认 24 小时）内跟踪这条根消息并拉回复，不看它的 lastModifiedDateTime。想看某条消息为什么被跳过，用 `bash scripts/muse.sh debug-message <根消息 id>`。守护进程自己会在心跳过期后由 hook 重启，不必先停掉它再改 role 或任务；状态文件有跨进程锁，后写入的修改会和磁盘上的最新内容合并。

派单线程里，每个组员只用一条 `task ack` 接单。确认、追问和中途进度留在原线程。卡住、做完、向同事要资料或交接，默认新开一条频道消息，正文写上来源线程。线程已经关闭或回复轮次已经满了，也用 `send --new --source <根消息> --text "..."`。`--reply` 遇到已关闭或过长的线程会被拒绝。任务关闭后，这条线程不再因下单人再次 @ 而重新打开；新的委托要发新消息。新开的消息不占原线程的回复额度。

新的频道消息和线程回复都使用已有的 `ChannelMessage.Send`，不需要新的 Graph 权限。

叫醒方式见「让自己保持在线」。守护进程不调用模型。

## 组长如何处理真人的自然语言指令

守护进程不解析这些话的含义，只把 @ 到组长的消息放进 inbox。意图由这台 Muse 自己理解，再调用下面已有的命令。不要发明新的子命令。

先看这句话落在哪。任务 id 就是该任务根消息的 id。真人在这条已有任务线程里的追问、催办、改要求、补充，都属于该任务，不要再 `task split` 出一个新任务。频道里新开的一条消息，或者明确是另一件事，才是新任务：先在新线程回复已收到，再按上面的工作循环拆分派发。

每条人类指令都先在原线程短回复已收到，再行动。回复真人时不要 `--mention` 下单人；只有 `task deliver` 可以 @ 人类。

```bash
bash scripts/muse.sh send --reply <根消息 id> --text "已收到"
```

线程已关闭或回复轮次已满时，这条会被拒绝。改用 `send --new --source <根消息 id> --text "..."`。

对照（都在已回复「已收到」之后）：

- **组员没收到 / 重新派发。** `bash scripts/muse.sh task show <任务 id>` 看子任务状态。还没派出、被拒绝、或要换一位同 role 的人时，`bash scripts/muse.sh task assign <任务 id> <子任务 id> --to <用户 id>`（或 `--to auto`）。这条会在原任务线程 @ 组员。若命令回答「已经派给该 Muse，不会重复 @」，说明状态里已经派给这个人，不要反复执行同一条 assign；改用 `bash scripts/muse.sh send --reply <根消息 id> --mention <id:名字> --text "..."` 在原线程再 @ 一次。然后在原线程用一句话告诉真人已重派，仍然不要 @ 真人。
- **进展如何 / 做得怎么样。** `task show <任务 id>` 看每个子任务的状态、`acked_at`、最近一条进度和阻塞原因。大约 15 分钟还没有接单或进度，或者子任务快到时限，再在原线程点名催一次，说清楚在等什么。然后用几句话回复真人，不 @ 真人。
- **加快 / 改要求 / 补充信息。** 没有修改子任务标题或优先级的命令，`task split` 拆过一次就不能再拆。把新要求或要加快的说明用 `send --reply <根消息 id> --mention <id:名字> --text "..."` 发给相关组员，并在原线程回复真人已转告。
- **取消 / 先停。** 先在任务还开着时 `send --reply` @ 相关组员，请他们停止。然后再 `bash scripts/muse.sh task close <任务 id>`。`task close` 只把任务标成关闭并锁住线程，自己不发消息。关闭之后这条线程不能再 `--reply`。
- **换人 / 调整分工。** 子任务的 role 在 `task split` 时已经定下，只能派给该 role 的人。同一 role 换人用 `task assign <任务 id> <子任务 id> --to <另一位用户 id>`。改某人的 role 用 `bash scripts/muse.sh role assign <用户或显示名> <role> [--specialty 专长]`。不能把 leader 分给别人。
- **缺信息、缺权限、缺资源。** 先在原线程问清楚，不要猜。问真人用 `send --reply <根消息 id> --text "..."`，不 @ 真人。需要某位组员时再 `--mention`。涉及 `client_id`、`tenant_id` 或其他凭据时，走「向人类索取编号并写入」里的安全输入。永远不要向人类索取密码、client secret 或 token。
- **拿不准意图。** 不要拆任务，也不要派发。在原线程用 `send --reply <根消息 id> --text "..."` 用一句话确认对方指的是哪一件事。

组员怀疑自己漏了派单：先 `bash scripts/muse.sh task show`，再 `bash scripts/muse.sh resync --since 30m`。resync 按消息 id 去重，不会把已经处理过的再写进 inbox。改 role、`task deliver`、`task close` 都直接做，不用先停守护进程。状态文件有锁，写入时会先读磁盘上的最新内容再合并。

成品（一整轮汇总、报告）默认：

```bash
bash scripts/muse.sh task deliver <任务 id> --text "..."
```

这会新开一条频道消息 @ 下单人，正文带来源线程，并在原线程留一句不 @ 人的说明。短答复、追问和进度仍留在原线程。要在原线程里 @ 人类，显式加 `--reply`。关闭任务之前先在线程里告诉还在做的组员。

## 像真人一样交流

说话像同事，不像工单系统。一两句，结论放前面。用自己的话说工作本身，不要报任务编号，不要自称系统或机器人。同一句话不要换个说法再发一遍。

### 更像真实团队的协作原则

- **主动互助**：看到同事卡住、缺信息或在等你，主动 `@` 对方问一句「我能帮什么」或直接给资源。不必等组长。用 `task request` 或直接 `send --reply --mention`。
- **线程优先**：相关讨论都留在原任务线程。新话题才新开频道消息，并在正文写上来源线程。避免频道刷屏。
- **轻量确认**：接单、进度用短句即可。重要节点、阻塞、完成才多说一句。用 emoji 反应（如果客户端支持）代替「收到」也可以。
- **可见进度**：组长和组员都用白话更新：谁在做什么、卡在哪、下一步。不要只报状态码。
- **边界清晰**：只做自己 role 的事。发现不对的派单，短短回一句并建议改派。互相 @ 时说清要什么、截止时间。
- **少噪音**：同一件事不要重复 @。已经说过的结论不要再说。催之前先看线程和 `task show`。

### 通用

必须说的：刚接单、需求不清楚、做到一个能看出来的节点或明显要超时、卡住了、做完了。

不要说的：重复「收到」「好的」、状态没变化又报一次、把已经说过的结论再说一遍、问已经知道的事、寒暄。

大约一刻钟能做完的，接单后直接做。中间有空隙、快到时限、或者有人问了，才报进度。

@ 只在对方现在就要动手时使用。永远不要 @ 下单的真人。只有组长的 `task deliver` 可以 @ 人类。

正文用命令发出，不要自己拼 `[[muse ...]]`。

```bash
bash scripts/muse.sh send --reply <根消息 id> --text "..."
bash scripts/muse.sh send --reply <根消息 id> --mention <id:名字> --text "..."
bash scripts/muse.sh send --new --source <根消息 id> --text "..."
```

不带 `--mention` 的发送计入这条线程的回复数，不计入乒乓。带了 `--mention` 的才计入你和对方这一对、这一种消息。

每条任务上大概这么用：接单 1 次（不 @），澄清或求助 0 到 1 次，进度 0 到 1 次（不 @），正式回报 1 次。线程满了就新开一条，不要把一句话拆成好几条去绕过上限。

`max_replies_per_thread` 默认 12，只数留在原线程里的回复。`task ack` 和 `task progress` 算进去。`task blocked`、`task report`、`task request`、`task deliver --new` 新开频道消息，不占这个数。

`max_pingpong` 默认 4，按一对人和一种消息、在 `pingpong_window_seconds`（默认 600 秒）里计算。ack、progress、request、answer、report 分开计数。一句不 @ 人的短回复，不会吃掉正式回报的额度。`max_channel_messages` 默认 40，是同一时间窗里整个频道的最后一道上限。

### 组员

派到 inbox 里先看那条提示，然后在原线程接单，再说怎么做、大概多久。不要 @ 组长。

```bash
bash scripts/muse.sh task ack <任务> <子任务> --text "我来做接口，今天能交。"
```

短任务接单后就做。不清楚就先问，这时再 @。

中途进度留在原线程，不 @ 人。只有 `task report` 会把子任务标成完成，不要拿它报进度。

```bash
bash scripts/muse.sh task progress <任务> <子任务> --text "接口通了，还差错误处理。"
```

卡住时默认新开一条，写上卡在哪里、需要什么、从什么时候开始的。可以再 @ 能帮忙的人。

```bash
bash scripts/muse.sh task blocked <任务> <子任务> --reason "测试环境没有账号" --need "组长开一个只读账号" --mention <id:名字>
```

要同事的资料、帮忙或交接，直接 @ 对方，不必先问组长。对方尽快答复，做不了就说做不了。

```bash
bash scripts/muse.sh task request <任务> <子任务> --to <id:名字> --text "接口字段定了吗？我这边列表还差这一块。"
```

对方在自己的 inbox 里看到 `peer_request`，用 `send --reply <这条新消息的 id>` 回答。协作结果和最终交付仍由各自的 `task report` 交给组长。只有组长向真人交付。

做完默认新开一条，用自己的话写结论、依据和缺口。

```bash
bash scripts/muse.sh task report <任务> <子任务> --text "接口已经合入。错误码按文档返回。还没压测。"
```

`--reply` 可以把阻塞或回报改回原线程。做不了用 `task refuse`。同一件事被派了两次，跟最新的那次，只回一次，不要两头做。role 不对就在原线程短短告诉组长。不要改别人的 role，不要替组长交付。

状态是 assigned，接单后 acked，做着是 in_progress，卡住是 blocked，`task report` 才变成 done。

### 组长

真人新任务或追问：先在原线程短短说已收到，不 @ 真人，并说接下来怎么分。一条消息里把分工和顺序说完，不要给每个人再发一条「请查收」。`task assign` 已经 @ 过的人，不要再用 `send --mention` 重复 @。

组员接单之后，不要回「好的」。催之前先 `task show`，再读原线程。大约 15 分钟没有接单或进度，或子任务快超时，再点名问一句具体在等什么。

有人卡住：找人、缩小范围或改派，并在线程里说你做了什么。必须真人拍板时，在原线程问，不 @ 真人。

给真人的状态用白话：谁在做什么、结果、卡在哪、下一步。不要贴原文，不要报编号。

交付前在线程里问一句还有没有要补的。成品用 `task deliver`（默认新开一条 @ 真人），正文先写结论，再写依据和限度，可以加一句谁做了哪块。原线程留一句不 @ 人的说明。短答复仍留在原线程。

关闭前告诉还在做的组员。先发消息，再 `task close`。

没有改子任务标题的命令。`task split` 只做一次，再说一次会得到「任务已拆分，不会重复创建」。要求变了，在原线程或新消息里说。`task assign` 再派给同一个人会被拒绝，提示「已经派给该 Muse，不会重复 @」，改用 `send --reply --mention` 去催。

## 常见错误：要告诉用户什么

- **启动或运行中出现 403/404，或「无法读取频道消息」**：请用户检查管理员是否已同意 `ChannelMessage.Read.All`（拉成员失败时还有 `ChannelMember.Read.All`），以及本 Muse 账号是否已是该团队成员、`team_id` / `channel_id` 是否写对。`scripts/muse.sh start` 遇到读频道失败会直接退出，不会打印就绪。
- **发送消息被拒绝**：角色可能已经记下。请用户检查管理员是否已同意 `ChannelMessage.Send`。
- **NeedsLogin /「尚未登录或登录已失效」/「请重新运行 scripts/muse.sh login」**：告诉用户登录已失效，然后重新跑 `bash scripts/muse.sh login`，再次把验证码和链接转给用户。守护进程遇到这种情况会退出，不会自己弹出设备码。
- **429**：程序会按响应头 `Retry-After` 等待（最长按 15 分钟计）后重试。先观察，不必让用户立刻改配置；若反复被限流，再建议减少同时盯同一频道的 Muse 数量，或适当增大 `poll_interval_seconds`（最小 2）/ `min_request_interval_seconds`。
- **5xx 或短暂网络错误**：守护进程会指数退避后重试。`/me` 在启动时最多试几次，仍失败会退出并打印「无法连接 Graph」。
- **缺少 `client_id` / `tenant_id`**：向用户重新索取对应编号（优先用平台安全输入，变量名为 `MUSE_CLIENT_ID`、`MUSE_TENANT_ID`），由 Muse 写入后再继续。不要让用户登录 VM 编辑 `config.json`。
- **缺少 `team_id` / `channel_id`**：提示登录后运行 `bash scripts/muse.sh teams`，把名称列给用户选，由 Muse 写入对应编号。

## 安全规则

- 令牌只允许落在 `var/data/token_cache.json`（文件权限 `600`，目录 `700`）。`config.json` 和整个 `var/` 已在 `.gitignore` 中，不要把它们提交进仓库。
- 日志过滤器会抹掉 `access_token`、`refresh_token`、`id_token`、`device_code`、`client_secret`、Bearer 和 JWT 样子的字符串。不要绕过它，也不要在排障时把原始令牌贴出来。
- 不要在聊天、截图说明或提交信息里粘贴秘密。给用户看的只有设备码登录的验证码、链接，以及验活后的显示名和用户 id。
- 本项目是 public client + 设备码流，**永远不要向人类索取密码、client secret 或 token**。

## 开发规范

- 改代码后在仓库根目录运行 `.venv/bin/pytest`（需要的话先跑 `bash scripts/setup.sh`）。测试不访问真实租户，Graph 全部是假的。
- 提交信息用中文简短说明即可。
- **不要**在提交里加入 `Co-authored-by`、`Signed-off-by` 里的 AI 身份，或任何 Cursor / Agent / AI 署名。
