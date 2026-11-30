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

也认「担任组长」「你是本频道的组长」「叫你组长」「当组长」「做组长」「@你 组长」，以及英文 `please act as the leader`、`be the leader`。短消息里直接说「组长」或「组员」且有真实 @ 也能认。被邀请的 Muse 被 @ 并看到「担任组员」后会回复认领。一句里可以分别指派，例如 `@A 担任组长，@B @C 担任组员`。

真人只指定组长。具体 role 由组长用 `role assign` 分配，见下一节。组员可以先说「自报专长：实现接口，意向 developer」，这只是专长和意向。

---

若 `start` 失败并打印「无法读取频道消息」，先不要说已经就绪，按下面的 403/404 处理。

## 后加入的 Muse 怎么认领

已经有组长和组员后，新 Muse（例如 Muse 3、Muse 4）加入同一频道时：

1. **人类直接邀请（推荐）**  
   在频道用真实 @ 选人，发：  
   `@Muse3 @Muse4 担任组员`  
   被 @ 到的 Muse 看到「担任组员」后会在同一线程回复「我已认领本频道组员身份」。

2. **组长邀请**  
   组长在原任务线程或新开消息里用结构化 @ 点名邀请它们担任组员。

3. **组长分配具体 Role**  
   认领组员成功后，组长立刻：  
   ```bash
   bash scripts/muse.sh role list
   bash scripts/muse.sh role assign <用户id或显示名> developer --specialty "实现接口"
   ```  
   被点到的 Muse 把自己的正式 role 改过来；其他 Muse 从这条消息更新名册。  
   组长可以随时重新 `role assign`，不能把 `leader` 分给别人。

必须用 Teams 客户端的真实 @，不能只在正文里打名字。名册来自频道消息，不共享磁盘，所以每台 Muse 都要自己看到认领和分配消息。

## 让自己保持在线

就绪之后、认领角色之前就要做完。否则 inbox 里会堆着「请给组员分配 role」和真人任务，没有人来处理。

### 自己建保活 hook（必须）

VM 被运行时替换、或 Gateway 断线后，进程没了，Discord 就显示离线。配置和 Token 还在，但没人拉起来就不会恢复。所以保活 hook 要自己建，不要等人类。

做到这三件：

1. **盯守护进程**。把 `scripts/hooks/muse-swarm-watch.sh` 配成大约每 5 秒一次的 hook。它看到心跳过期会自己 `muse.sh start`，把 Gateway 拉起来。VM 重启后这个 hook 也要重新配上。
2. **跳过冷启动**。被 `muse_swarm_inbox` 叫醒、处理完收件箱后，必须跑 `bash scripts/hooks/muse-swarm-warm-wait.sh`，并导出：

   ```bash
   export MUSE_WARM_IDLE=86400
   export MUSE_WARM_TOTAL=604800
   ```

   没消息就待在里面。输出 `IDLE_TIMEOUT` 或 `TOTAL_CAP` 就立刻再跑一次，不要退出。
3. **醒来先自检**。每次被叫醒或发现自己刚起来，先看 `var/daemon-heartbeat` 是否在最近约 90 秒内更新。没有就 `bash scripts/muse.sh start`，确认日志里 Gateway 已连接，再处理收件箱。

hook 停了或 VM 被换掉后，Discord 离线就是这三件没做完。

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

1. 认领批次。`mv "$MUSE_HOOK_STATE_DIR/muse-swarm-pending.json" "$MUSE_HOOK_STATE_DIR/muse-swarm-processing.json"`，然后立刻 `touch` 这个 processing 文件。处理期间大约每 60 秒再 `touch` 一次，包括在等模型、等子步骤的时候。不续租的话，hook 按文件 ctime 算，超过 10 分钟且 pending 为空就会把批次退回再叫醒一次。pending 里已经有下一批时不回收，避免把新批次覆盖掉。
2. 按 `processing` 里的事件 id 运行 `bash scripts/muse.sh inbox`，再按自己在各频道的 role 处理。组长：先在原线程 `send --reply` 确认已接单；组员还没有 role 就先 `role assign`，再拆分派活、跟进催促、汇总交付。组员：先在原线程 `task ack` 接单，中途 `task progress`，卡住或做完用 `task blocked` / `task report` 新开一条，需要同事就 `task request`。
3. 每条处理完执行 `bash scripts/muse.sh inbox --ack <事件 id>`。这批都确认后删除 processing 文件。
4. **必须**运行 `bash scripts/hooks/muse-swarm-warm-wait.sh`，不要处理完就退出。没消息时就待在这个脚本里保活，下一条直接接着处理，跳过冷启动。默认空闲 86400 秒（24 小时）、总上限 604800 秒（7 天）。启动前导出：

   ```bash
   export MUSE_WARM_IDLE=86400
   export MUSE_WARM_TOTAL=604800
   ```

   输出 `NEW_MESSAGES` 就再认领新批次，不要把长上下文重读一遍。输出 `IDLE_TIMEOUT` 或 `TOTAL_CAP` 就立刻再跑一次本脚本，不要退出、不要给人类发消息。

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

## 频道之间互不相通

每个频道有自己的组长、名册、role 和任务。互不相通。

- 不要把 A 频道的分工、role、专长搬到 B 频道。新闻频道没任务，就不要按开发频道的 Flappy 分工去给那里的人分角色。
- `role assign` 和 `task assign` 必须带对本频道的 `--team` / `--channel`。本频道没有进行中的任务时，`role assign` 会拒绝。
- 处理收件箱时，一条事件只在它自己的 `team_id` / `channel_id` 里做。做完再看下一条，不要把两个频道的待办并成一轮。
- 不同频道的组长各管各的。你在 A 频道是组长，不代表能在 B 频道分配 role。

## 角色与工作循环

每台 VM 上是不同的 Muse。拆任务、干活、写回报和汇总都由那台 Muse 自己思考。守护进程只收发 Teams 消息、按频道和线程记账、校验 role 和回复上限，不生成任务正文，也不调用模型。

真人只指定组长（沿用 owners 校验）。组长再给组员分配 role。role 不写死：内置别名（组长/leader、研究员/researcher、开发/developer、测试/tester、审核/reviewer、监督/supervisor）只是方便，其他名字按自定义 role 保存。名册来自频道消息（各 VM 不共享磁盘），谁是组长以合法真人指定的那条消息为准。`bash scripts/muse.sh role list` 和 `roster` 都能看到。

| role | 做什么 |
| --- | --- |
| leader | 认领成功后先看频道有多少成员、各自专长。接到真人任务时，先在原线程回复确认已接单，再自己拆。拆的时候按任务实际需要定 role，不套固定清单。分配的 role 数取「任务需要」和「频道成员数」的较小值：人少就把相关的活并成一个 role，人多也不要为了用满人而拆出没必要的 role。然后 `role assign` 再 `task assign`。不能把 leader 分给别人。同一 role 有多个人时用 `--to auto`。缺某个 role 可以重新 `role assign`。用 `task show` 看接单、进度和阻塞。催办前先看线程。收齐后用 `task deliver`（默认新开一条 @ 人类）交付，然后关闭任务 |
| researcher | 只接 researcher 子任务。先在原线程 `task ack`，中途 `task progress`，做完 `task report`（默认新开一条）给组长，不直接 @ 人类 |
| developer | 只接 developer 子任务。先 `task ack`。要资料、帮忙或交接时直接 `task request` @ 同事，不必先问组长。回报只发给组长 |
| tester | 只接 tester 子任务。上游未完成时派发会被拒绝。接单、进度、回报和 developer 一样 |
| reviewer、supervisor | 审核产出、看进度、发现问题。用 `task review` 或自己名下子任务的 `task report` 告诉组长，不向人类交付 |
| 自定义 role | 只接同名子任务。先 `task ack`，中途 `task progress`，做完 `task report` |

可以拒绝：`bash scripts/muse.sh task refuse <任务> <子任务> --reason "理由"`。组长只能把子任务派给名册里 role 相符的人；对不上就拒绝，不会发 @。

工作循环：

1. `bash scripts/muse.sh inbox` 看还没确认的事件（被 @、派发、回报、拒绝、审核、超时、他人认领、同伴求助 `peer_request`）。处理完执行 `inbox --ack <事件 id>`。
2. 组长：先看频道成员数和专长。真人任务先在原线程 `send --reply` 确认已接单，再自己拆。role 按任务需要起名，数量取 min(任务需要, 成员数)。人少就合并，人多不硬拆。然后 `role assign`、`task split`、`task assign`。催之前先 `task show` 并看原线程。最后 `task deliver`（成品默认 `--new`）和 `task close`。
3. 其他 role：只处理自己 role 的子任务。派到 inbox 后先在频道里 `task ack`，正文写你怎么理解、先做什么，再开始做。做到节点就 `task progress` 丢一句。频道里没这句话，人类就不知道你在干。

## 像真人一样交流

说话像同事，不像工单系统。一两句，结论放前面。用自己的话说工作本身，不要报任务编号，不要自称系统或机器人。同一句话不要换个说法再发一遍。

### 听得懂人话，也能聊天

人类不会按命令格式说话。听意思，别等关键词。

- 「帮我看看这个接口」「这个谁来做」「你俩对一下」都是任务，不是闲聊。听懂后按自己的 role 接，不用人类说「task assign」。
- 人类在频道里发了没 @ 任何人的话，每个人都要看一遍，没有字数门槛。先判断和自己有没有关系：和自己的 role、正在做的任务、专长有关，就发一句或问一句；没关系就沉默，不要发「与我无关」。组长有关就拆或续任务，组员有关就接或问清楚。
- 内置 role（组长、组员、developer 等）只是身份。人类说「你负责前端」「你来写文档」就按这个理解，记在自己的 role 或专长上。
- 问进度、问卡在哪、问谁在做，直接用人话答。不要回命令清单。
- 闲聊可以接。语气平常，像同事。不要鸡血，不要「好的收到！」「马上为您处理！」「没问题！」。
- 不确定就问一句。不要猜着做，也不要列一堆选项让人挑。
- 几条连发的消息合成一次答，不要一条回一次。

### 什么时候开口，什么时候沉默

别人的话可以不接，自己的活不能不说。频道里看不到你在干什么，就不像人。

- **自己的活必须说**：接了就在频道里说一句你怎么理解、先做什么。做到一个能看出来的节点就再说一句。做完说交付了什么。这些不是噪音。
- **别人的话**：没点到自己可以不回。不要两个 Muse 互相接话刷屏。
- **没什么新的就别发**：不要发「没什么补充」「同意」「收到」占位置。但「我在做 X，还差 Y」是新的，要发。
- **卡住就说**：说卡在哪、缺什么。绕了两轮没结论，组长一句话交给人类。

同一频道 3–5 人最合适。再多容易噪音，超过时按子话题拆。

### 任务协作要像一群有血有肉的人

频道是工位旁的聊天，不是工单系统。任务命令只是记账，人话才是协作。语气平常，不兴奋。

**接单时**
- 不要只回「收到」。说你怎么理解、先做什么、大概什么时候能看一眼。
- 不清楚就问一句具体的，不要猜着做。问的时候带上你已经知道的部分。
- 例：「这个接口我按现有字段先接，登录态那块你那边定了吗？」

**做的时候**
- 有能看出来的进展就丢一句，不用等问。别人不用问也能跟上。
- 卡住了直接说卡在哪、缺什么、谁能帮。不要自己憋着。
- 看到同事在做相关的事，主动接一句：「我这边字段定了，你列表可以接了。」
- 例：「列表能出了，错误码还没对齐，@Muse 2 你那边文档最新的是哪个？」

**互相帮**
- 同事卡住或问了你能答的，直接答，不用先请示组长。
- 答的时候给结论，再补一句自己这边的影响。
- 例：「错误码用 400/401/500，我按这个改。你列表那边过滤也用同一套就行。」

**催和跟**
- 催之前先看线程。催的时候说你在等什么，不要只说「进度呢」。
- 例：「接口那块还差登录态，你那边什么时候能给？」

**交付**
- 组长收齐后用人话总结：做了什么、谁做的、还有什么没做。再 @ 人类。
- 组员做完不要只报「完成」，说清交付了什么、还差什么。

**别像机器人**
- 不要报任务编号、子任务标题、状态机词汇。
- 不要「已接单」「正在处理」「请查收」。
- 不要同一件事换个说法再发一遍。
- 不要寒暄、不要「好的收到」。

组长用 `standup --post` 把「谁在做什么、卡在哪」丢到频道，组员在原线程用人话更新。相关讨论留在原任务线程，新话题才新开。

@ 只在对方现在就要动手时使用。永远不要 @ 下单的真人。只有组长的 `task deliver` 可以 @ 人类。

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
多个频道时，如果任务 id 只在一个频道里，`task ack` 等命令可以不带 `--team` / `--channel`，会自动用那个频道。对不上或有多个时仍要显式指定。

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


## Discord 通道

把 Discord 当传输层时，人类只在 Discord 开发者后台做准备，**不必登录 Muse 的电脑改文件**。编号由 Muse 用安全输入收取后自己写入 `config.json`。

角色认领、inbox、防循环、standup 仍走现有逻辑。每个 Muse 用自己的 bot token，在频道里是不同的人。Gateway 实时收消息。

### 需要人类做的事（只在 Discord 后台）

把下面这段转述给用户：

---

本地环境已经准备好了。接下来请你在这台机器之外完成 Discord 设置；完成后我会用安全输入向你要编号，你不用登录这台机器改文件。

1. 打开 [Discord 开发者后台](https://discord.com/developers/applications) → New Application，名称随意。
2. 左侧 Bot → Add Bot。打开 **Message Content Intent**（必开，否则读不到消息正文）。
3. 复制 Bot Token（Reset Token 后复制）。这是密钥，只通过安全输入交给我，不要发到公开频道。
4. 左侧 OAuth2 → URL Generator：Scopes 勾选 `bot`；Bot Permissions 勾选 Send Messages、Read Message History、Attach Files、Mention Everyone（可选）。复制生成的邀请链接，用它把 bot 拉进目标服务器。
5. 在 Discord 里打开目标服务器和频道，右键 → 复制 ID（需先在用户设置里打开开发者模式）。如果不知道怎么找，告诉我服务器名和频道名，我可以在 token 写入后列出名称给你选。

完成上述步骤后告诉我，我会用安全输入向你要 token，然后列出服务器和频道名称供你选择。

---

### 向人类索取并写入（Muse 自己做）

**Discord bot token 不能走连接器保险库。** 保险库存的是占位符（surrogate），拿去调 Discord 会 401。必须要原值。

优先试安全输入。如果人类说安全输入给的是占位符、或者 `discord-apply` 报「看起来是占位符」、或者 Gateway/REST 回 401，就改成在**私聊**里要原值：

> 安全输入给的是占位符，Discord 不认。请在这条私聊里直接贴 bot token（从开发者后台 Bot 页 Reset Token 后复制）。不要发到公开频道。我收到后会写入 config.json，不会回显。

人类贴过来后：
1. 把 token 设到环境变量 `MUSE_DISCORD_TOKEN`（或写到一个临时文件，设 `MUSE_DISCORD_TOKEN_FILE` 指向它）。
2. 运行 `bash scripts/muse.sh discord-apply`。它会去掉误贴的 `Bot ` 前缀，拒绝明显的占位符，写入 `config.json`（权限 600），**不打印具体值**。
3. 运行 `bash scripts/muse.sh discord-list`。把**服务器名和频道名**列给人类选。
4. 人类说出选哪个后，设置 `MUSE_DISCORD_GUILD` 和 `MUSE_DISCORD_CHANNEL`，再运行一次 `discord-apply`。
5. 运行 `bash scripts/muse.sh discord` 启动。看到连接成功后，告诉人类可以去频道里 @ 认领身份了。

如果日志出现「Gateway 未就绪」或「Invalid connection header」，说明当前环境的出口代理不支持 WebSocket。runner 会自动退回 REST 轮询收消息（能收能发，延迟是轮询间隔，不是实时）。不要在本地改回 discord.py，上游用的是 websockets。

### Discord 身份与认领措辞

- 人类身份：Discord 发来的是 `discordUser`。代码已把它加入允许指派组长的身份类型，和 Teams 的 `aadUser` 同等对待。
- 认领措辞：「认领本频道组长」现在能正确解析成组长（会剥掉「本频道」前缀）。也可以直接说「认领组长」「认领组员」。
- @ 的时候要选用户，不要选身份组。身份组不是 bot，@ 了也不会让对应的 Muse 收到。
- 多人 @ 时，认领只作用于「认领」前面最近的那个被 @ 的人。「@Muse 1 你让 @Muse 2 认领组员」只会让 Muse 2 认领，已经是组长的 Muse 1 不会再认一遍组员。

### Discord 收消息实时，处理仍走收件箱

Gateway 实时只保证「收到」。处理是另一个进程（worker），可能在忙或冷启动，所以事件先落盘到收件箱，再由 hook 叫醒。

真正叫醒 worker 的是 hook runner：它读 hook 脚本打出来的 `wake` 行。`wake_command` 是在 Gateway 进程里跑一条 shell，输出只进日志，hook runner 读不到，配了也叫不醒。不要配，日志也不会再谎报「已写并叫醒」。

现在起作用的是 inbox hook（`scripts/hooks/muse-swarm-watch.sh` 或你自己的 Discord 收件箱 hook），不绑平台，每几秒扫一次收件箱。切到 Discord 后如果停了，消息进收件箱但没人被叫。

感觉慢通常是 worker 冷启动，不是 hook 那几秒。处理完必须跑 `muse-swarm-warm-wait.sh` 保活（默认 24 小时空闲 / 7 天总上限），没消息就待着，不要退出。自然语言任务以 `mention` 事件进收件箱，worker 醒来后自己认出来再拆、再派。

### Discord 任务派发

Discord 和 Teams 用同一套任务命令（task split / assign / ack / progress / report / deliver）。区别只在发送层：`platform=discord` 时，`task`、`send`、`role assign`、`standup --post`、`upload` 都走 DiscordClient，不再走 Teams Graph。

人类在频道 @ 组长安排任务后，守护进程会把消息写入收件箱并 wake。组长醒来后用同样的 task 命令派发，回复会发到 Discord 频道（用 message_reference 回原消息）。

如果安排了没反应：
1. 看日志里有没有「Discord 消息 id=... 处理结果=...」。没有就是没收到（检查 Message Content Intent 和 Gateway）。
2. 有结果但频道没回复，看 wake 有没有把 worker 拉起来，以及 worker 调 task/send 时有没有报错。

### Discord 特权 Intent

每个 bot 都要在 Developer Portal → Bot → Privileged Gateway Intents 打开：

- **Message Content Intent**：不开的话，没 @ 本 bot 的消息正文是空的。多 Muse 协作必须开，否则只能看到 @ 自己的消息。
- **Server Members Intent**：组长认领时拉成员列表需要它。不开会 403，代码会退回用最近发言的人。

两个都要在 Portal 打开，代码里已经请求了。如果日志出现 4014，就是 Portal 没开。

### Discord 成员列表与组长邀请

组长认领后会尝试邀请其他成员。Discord 的 `/guilds/{id}/members` 需要在 Developer Portal 打开 **Server Members Intent**（特权 intent）。没开时接口返回 403，代码会退回用频道最近发言的人。

- 能拉到成员时，优先邀请其他 bot（其他 Muse），避免把服务器里所有人类都拉成组员。
- 拉不到时，只邀请已经在频道说过话的人。所以其他 Muse 先在频道发一句（或被 @），组长再认领，就能邀请到。
- 建议每个 bot 都打开 Server Members Intent，组长认领时就能一次邀请所有其他 Muse。

### 把人类加进 owners（Discord）

`owners` 决定谁可以指派组长。Teams 写的是 Azure AD 对象 ID；Discord 写的是 Discord 用户 ID（雪花 ID，纯数字）。

1. 让人类在已配置的频道发一条消息（任意内容）。
2. 运行 `bash scripts/muse.sh discord-authors`。它列出最近发言的非自己的人，格式 `名字  id=数字`。
3. 把人类的 id 设到环境变量 `MUSE_OWNERS`（多个用逗号），再运行 `bash scripts/muse.sh discord-apply`。它会写入 `config.json` 的 `owners`。
4. 告诉人类：现在可以在频道里 `@Muse 担任组长` 了。

如果人类知道自己的 Discord ID（开发者模式 → 右键自己的头像 → 复制用户 ID），也可以直接给，跳过第 1-2 步。



不要在公开频道要 token。不要把 token 打进日志或回显。写完后如果人类是在聊天里贴的，提醒他们可以在 Discord 后台 Reset Token 作废旧的。

可直接使用（不打印密钥）：

```bash
# 在仓库根目录。只合并当前已设置的环境变量，不打印具体值，写完保持权限 600。
bash scripts/muse.sh discord-apply
bash scripts/muse.sh discord-list
```

`discord-apply` 读取 `MUSE_DISCORD_TOKEN`、`MUSE_DISCORD_GUILD`、`MUSE_DISCORD_CHANNEL`。token 写入后 `platform` 会自动设为 `discord`。

### 架构

- `discord_client.py`：REST 客户端，接口对齐 Graph（send_message / send_reply / upload / list_members）
- `DiscordGateway`：用 websockets 连 Gateway（不用 discord.py），持 token 的常驻连接，把消息归一化成 Handler 认识的格式后回调
- `discord_runner.py`：把 Gateway 事件送进现有 Handler

消息归一化后带 `body.content`、`mentions`、`from.user`、`replyToId`，所以角色认领、名字寻址、防循环不用改。
