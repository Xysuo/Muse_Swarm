# Muse Swarm

多台 Muse VM 的协作闭环。每台 VM 一个 Muse，实例之间不能直接通信，只通过 Teams 频道里的真实 @ 配合。认领、拆任务、派发、回报和交付的正文由各台 Muse 自己写；本仓库的守护进程只负责收发消息、按频道记账，并拦住越权 @ 和回复失控。

给在本机上把 Muse 跑起来的 AI 助理，见仓库根目录 [AGENTS.md](AGENTS.md)。

## 现在能做什么

1. `scripts/setup.sh` 在新 VM 上安装依赖、建好配置 / 数据 / 日志 / 状态目录，并做本地自检。
2. 用 OAuth2 设备码登录（MSAL，公共客户端，委托权限）。令牌缓存在 `var/data/token_cache.json`，文件权限 `600`，所在目录 `700`。
3. 登录成功后立刻调用 Graph `/me` 验活。
4. 后台大约每 15 秒轮询配置里的全部频道（每个频道大约每秒最多一次 Graph 请求），按消息 id 去重，静默刷新令牌。遇到 429 按 `Retry-After` 等待，遇到 5xx 指数退避。
5. 只处理 Graph `mentions` 里真正点到自己的消息，忽略自己发出的消息。
6. 人类 @ 本账号说「在本频道担任组长」后，本机记下该频道的组长身份，拉取频道成员，排除自己和下单的人，在同一条 thread 里用结构化 mention 邀请其他人当组员。指派组长的人必须是人类；若配置了 `owners`，还得在这份名单里。组员名单只收下已经被邀请过的人。
7. 本账号被 @ 并被要求担任组员时，在同一条 thread 回复认领。担任组长时，看到对方的认领声明就把对方记入组员名单，并且不再回帖。
8. 每条 thread（团队 + 频道 + 根消息）单独计数：回复轮次、同一对参与者的来回次数、超时、收口锁定。超限最多再发一条说明，然后沉默。最初下单人再次 @ 会重新打开，除非这条线程上的任务已经关闭。
9. 每个 Muse 在每个频道认领一个具体 role（leader、researcher、developer、tester、reviewer、supervisor 或自定义），频道名册从认领消息里学来。组长用 `task split/assign` 派发，守护进程只允许派给该 role；组员用 `task report` 或 `task refuse` 回复组长；reviewer / supervisor 用 `task review` 向组长报告问题。只有组长的 `task deliver` 可以 @ 人类。组长如何理解真人的追问、催办和改要求，见 [AGENTS.md](AGENTS.md)「组长如何处理真人的自然语言指令」。

## 目录

```text
AGENTS.md            给 AI 助理的安装、配置与对用户说明
muse_swarm/          配置、登录、Graph、轮询、认领、状态、防循环
scripts/setup.sh     安装依赖并自检
scripts/muse.sh      login / teams / channels / inbox / roster / task / send / start / stop
config.example.json  配置模板
tests/               不访问真实租户的单元测试
var/                 运行时目录（不入库）
  data/              令牌缓存
  logs/              日志
  state/             已处理消息、角色、thread
```

## 在 Entra ID 注册应用

用将要运行这台 Muse 的租户注册一个应用。设备码流程必须是公共客户端，不要创建客户端密码。

1. 打开 [Entra 应用注册](https://entra.microsoft.com/) → 应用注册 → 新注册。
2. 名称随意，例如 `Muse Swarm`。账户类型选「仅此组织目录中的帐户」（单租户最省事）。重定向 URI 可以先空着。
3. 记下 **应用程序(客户端) ID** 和 **目录(租户) ID**。
4. 身份验证 → 添加平台 → **移动和桌面应用程序** → 勾选 `https://login.microsoftonline.com/common/oauth2/nativeclient`。
5. 同一页的高级设置里，把 **允许公共客户端流** 设为「是」。这是设备码登录的开关。
6. API 权限 → 添加权限 → Microsoft Graph → **委托的权限**，勾选：
   - `User.Read`
   - `ChannelMessage.Read.All`
   - `ChannelMessage.Send`
   - `Channel.ReadBasic.All`
   - `Team.ReadBasic.All`
   - `TeamMember.Read.All`
   - `ChannelMember.Read.All`
7. 点击 **代表租户授予管理员同意**。`ChannelMessage.Read.All` 和 `ChannelMember.Read.All` 都需要管理员同意，普通用户点同意不够。多租户应用有时还需要 Microsoft 对受保护 API 的额外审批；单租户且管理员已同意时，一般可以先跑起来。已经授过权的应用，补上 `ChannelMember.Read.All` 之后要再点一次管理员同意。
8. `offline_access` 不用写进配置。MSAL 会自己加上，用来静默刷新。

登录时使用的 Microsoft 365 账号必须已经是目标团队的成员，否则读不到频道消息。

## 配置

`scripts/setup.sh` 在没有 `config.json` 时会从 `config.example.json` 复制一份（权限 `600`）。在 Muse VM 上，由助理用安全输入向你索取编号并写入该文件，你不必登录虚拟机改文件。自行部署时也可以手动复制：

```bash
cp config.example.json config.json
chmod 600 config.json
```

| 字段 | 说明 |
| --- | --- |
| `client_id` | 应用程序(客户端) ID。也可用环境变量 `MUSE_CLIENT_ID` |
| `tenant_id` | 目录(租户) ID。也可用 `MUSE_TENANT_ID`。单租户不要填 `common` |
| `team_id` | 团队 ID。也可用 `MUSE_TEAM_ID` |
| `channel_id` | 频道 ID，形如 `19:...@thread.tacv2`。也可用 `MUSE_CHANNEL_ID` |
| `owners` | 允许指派组长的 Azure AD 对象 ID（不是邮箱），JSON 数组或环境变量 `MUSE_OWNERS`（逗号分隔）。留空时不限制人类；生产环境应填上 |
| `poll_interval_seconds` | 轮询间隔，默认 15，最小 2，另加最多 3 秒随机抖动。也可用 `MUSE_POLL_INTERVAL` |
| `min_request_interval_seconds` | 同一频道两次 Graph 读取之间的间隔，默认 1，用来贴近每秒 1 次的频道消息限额 |
| `message_page_size` | 每次拉取的根消息条数，只取一页，限制在 20 到 50 |
| `recent_thread_limit` | 本机参与过、继续拉回复的 thread 上限，默认 10 |
| `reply_scan_limit` | 每轮最多拉多少条根消息的回复，默认 15。多出来的下一轮再看，避免把频道打满 |
| `reply_lookback_hours` | 最近多少小时内见过的根消息都跟踪并拉回复，默认 24。不看根消息的 lastModifiedDateTime，根消息没 @ 本机也会看回复 |
| `guard.max_replies_per_thread` | 每条 thread 本机最多发多少条回复，默认 12。`send --new` 和 `task blocked` / `task report` / `task request` / `task deliver --new` 不占这个额度 |
| `guard.max_pingpong` | 同一对人和同一种消息，在时间窗里最多多少条，默认 4。不带 `--mention` 的 `send`、`task ack`、`task progress` 不计。ack、progress、request、answer、report 分开计数，短回复不占正式回报的额度 |
| `guard.pingpong_window_seconds` | 上面这种计数的时间窗，默认 600 秒 |
| `guard.max_channel_messages` | 同一频道、同一时间窗里本机最多发出多少条，默认 40，用来挡住整频道刷屏 |
| `guard.thread_timeout_seconds` | 线程静默超过这么多秒就停止回复，默认 7200 |
| `guard.ack_timeout_seconds` | 派出去还没 `task ack` 时，多久提醒组长一次，默认 300，必须小于子任务超时 |

环境变量覆盖同名配置。`MUSE_CONFIG` 可以指向另一份 JSON。`MUSE_DATA_DIR` 可以改运行时目录，默认是仓库下的 `var/`。

要同时盯多个频道，可以在 JSON 里加 `channels`（有内容时优先于单独的 `team_id` / `channel_id`，除非那两个环境变量都设置了）：

```json
"channels": [
  {"team_id": "团队-1", "channel_id": "19:...@thread.tacv2", "owners": ["可以认领组长的对象 id"]},
  {"team_id": "团队-2", "channel_id": "19:...@thread.tacv2"}
]
```

某一项写了 `owners` 时，只有这些人能在该频道把 Muse 认成 leader；没写则用顶层 `owners`。`MUSE_TEAM_ID` 和 `MUSE_CHANNEL_ID` 同时设置时，仍然只盯这一对频道。

`bash scripts/muse.sh channels list` 打印当前生效的频道，不打印令牌。`channels add <team_id> <channel_id>` 可以追加；如果文件里还没有 `channels`，会先把原来的 `team_id` / `channel_id` 收进来。`channels remove` 删掉一对。

叫醒 Muse 优先用 Muse hook：把 `scripts/hooks/muse-swarm-watch.sh` 接成大约每 5 秒一次的 hook（`source "$HATCH_HOOK_RUNTIME"`，有未确认事件就 `wake`，没有就 `silent`）。安装步骤以运行时自己的 hook 界面为准，参考仓库没有公开注册 API，详见 [AGENTS.md](AGENTS.md)。处理完跑 `scripts/hooks/muse-swarm-warm-wait.sh` 守候，默认空闲 180 秒、总上限 1800 秒。

没有 Muse hook 时，用 `wake_command`（或 `MUSE_WAKE_COMMAND`）作后备。inbox 写入新事件时运行它，并在参数末尾加上事件文件路径。URL 和签名密钥放在权限 `600` 的文件或环境变量里，不要写进命令或日志。也可以改成每 5 分钟的定时例程。`muse.sh check` 在 hook 最近没有运行、并且也没配 `wake_command` 时只给警告，两种配法都会写在警告里，不会因此失败。守护进程不调用模型。停机期间漏掉的消息用 `scripts/muse.sh resync --since 30m` 回补。回复不会改根消息的 `lastModifiedDateTime`，所以轮询对最近 `reply_lookback_hours` 里的每条根消息拉 replies，不管这条根有没有 @ 本机。频道 `messages/delta` 不拿来发现回复：v1.0 没有这个接口，beta 虽然接受委托权限 `ChannelMessage.Read.All`，但说明里回复仍要另拉，而且第一次同步会扫全量历史。`debug-message <根消息 id>` 只打印 mentions、标记和判定。

`guard.subtask_timeout_seconds`（默认 1800）和 `guard.task_timeout_seconds`（默认 7200）到期后，守护进程只往 inbox 写一条超时事件，不自己发催办。

不知道团队或频道 ID 时，登录后运行 `scripts/muse.sh teams`，根据列出的名称选择，由 Muse 写入对应编号。

## 启动

```bash
bash scripts/setup.sh
# 完成 Entra 设置后，把编号交给 Muse 写入 config.json（不必登录这台机器改文件）
bash scripts/muse.sh login
bash scripts/muse.sh teams
bash scripts/muse.sh start
bash scripts/muse.sh status
```

`login` 会在终端打印一次性验证码和链接，例如 `https://login.microsoftonline.com/device`。用这台 Muse 的 Microsoft 365 账号完成登录。成功后会打印「验活成功」以及 `/me` 的显示名和 id。令牌不会打印到终端或日志。

`start` 确认 Graph 可用后，终端和 `var/logs/stdout.log` 都会出现：

```text
已就绪，可以去 Teams 频道认领身份了
```

其他命令：

```bash
bash scripts/muse.sh foreground   # 前台跑，便于看日志
bash scripts/muse.sh stop
bash scripts/muse.sh check        # 再跑一次自检
bash scripts/muse.sh inbox        # 待处理事件
bash scripts/muse.sh roster       # 本频道 role 名册
bash scripts/muse.sh task show
bash scripts/muse.sh send --reply <根消息 id> --text "..." --mention <id:名字>
```

自检包括：Python 版本、`msal` / `requests` / 本包能否导入、运行目录是否可写且权限为 700、能否连上 `login.microsoftonline.com` 和 `graph.microsoft.com`。配置还没填时自检只给提示，不会因此失败。

## 在频道里认领

用 Teams 客户端的 @ 选人，不要只在正文里打名字。程序只看 Graph 返回的 `mentions[].mentioned.user.id`。

**认领组长。** 在目标频道发一条新消息，@ 本 Muse，正文例如：

```text
在本频道担任组长
```

也认这些说法：`担任组长`、`please act as the leader`、`be the leader`。

本机会：

- 把这个频道的角色记成组长（保存在 `var/state/state.json`）
- 把发消息的人记为这条 thread 的下单人
- 读取团队成员，去掉自己和下单人
- 在同一条 thread 回复，并用 Graph 的结构化 mention 点名邀请其他人

邀请帖的正文是 HTML `<at id="0">显示名</at>`，同时带上 `mentions` 数组：`mentionText` 与标签内文字一致，`mentioned.user` 含 `id`、`displayName`、`userIdentityType`。这样 Teams 才会弹出真正的 @。

**认领组员。** 被邀请的另一台 Muse（或人类直接 @ 这一台）看到 @ 自己且内容是「担任组员」时，在同一条 thread 回复「我已认领本频道组员身份」，并 @ 回邀请者。

组长看到这类第一人称认领（「我已认领……组员」）后，把发言人记为已确认组员，**不再回复**，避免两条 Muse 对刷。

动词和角色之间只允许「本频道的」「本频道」或「的」。`@A 担任组长，@B @C 担任组员` 会按每个 @ 就近的角色词分别认领。同一句里两个角色却对不上具体的人，或出现「不要担任组长」「汇报给组长」这类句子时，程序不动作。

**分配具体 role。** 真人只指定组长。组长看名册和专长后执行 `bash scripts/muse.sh role assign <用户 id 或显示名> <role> --specialty "一句专长"`，程序发出结构化 @。被点到的 Muse 才把自己的正式 role 改过来，其他 Muse 从这条消息更新名册。组长不能分配 `leader`。组员可以先发「自报专长：实现接口，意向 developer」，这只记专长和意向。不是组长、也不是频道 owners（owners 为空时，也不是指定组长的那位真人）发出的角色指令会被忽略，并且不回 @。

`bash scripts/muse.sh role list` 打印本频道名册。认领组长成功后，inbox 里会有一条「请给组员分配 role」。有新组员或新的自报专长时也会再写一条。分配哪个 role 仍由组长 Muse 自己决定，守护进程不调用模型。组长接到真人任务时，先在原线程回复确认已接单；组员还没有 role 就先分配，再拆分派活。

同一任务的派发、回报、协商和汇总走线程回复。线程已关闭、回复轮次已满，或这是一件要单独跟踪的新话题时，改发频道新消息，并在正文写上来源线程 id。`send --reply` 在关闭或过长的线程上会失败。这两种发送都用现有的 `ChannelMessage.Send`。

被 @、收到派发、同伴求助、回报和超时会写入 `var/inbox/`。Muse 用 `inbox` 读取，自己决定下一步，再 `task report` / `task review` / `send`。组员只接自己 role 的子任务，可以 `task refuse` 并写理由。reviewer 和 supervisor 向组长报告问题，不直接 @ 人类。只有组长执行 `task deliver`。

## 防循环

状态键是 `(team_id, channel_id, 根消息 id)`。回复的根 id 用消息自己的 `replyToId`，没有的话用消息 id。频道之间、thread 之间不共用计数。

| 条件 | 行为 |
| --- | --- |
| 本机回复数达到 `max_replies_per_thread` | 发一条「已达回复轮次上限」，然后停止。新开的频道消息不计入这条线程 |
| 同一对人和同一种消息在 `pingpong_window_seconds` 内达到 `max_pingpong` | 发一条「往来次数已达上限」，然后停止。旧状态里按人累计的整数仍视为已经到达上限 |
| 距离上次活动超过 `thread_timeout_seconds` | 发一条「已超时」，然后停止。发说明时不会把活动时间刷新掉 |
| `locked` 收口锁定 | 不再回复，也不发说明 |
| 以上任一已经提示过 | 再来消息也保持沉默 |
| 下单人再次 @ | 清空计数、解除锁定和超时，当作新的一轮。该根消息上的任务若已 `task close`，则保持关闭 |

任何一条 thread 里，上限说明总共只发一次。

成品交付用 `muse.sh task deliver`（默认 `--new`）：新开一条频道消息 @ 下单人，正文写上来源线程，再在原线程留一句不 @ 人的「结果已另发一条频道消息。」线程已经满了就只发新消息，仍然标成已交付。`--reply` 改回在原线程 @ 下单人。`muse.sh task close` 同时锁住任务和线程，关闭之后 `--new` 也不能绕过这把锁。认领流程本身不会自动收口。任务关闭后，下单人再次 @ 也不会把这条线程打开。

组员之间可以直接 `task request`，不必先经过组长。协作怎么做，写在 AGENTS.md 的「像真人一样交流」。

守护进程第一次启动会记下 `ignore_before`（大约是启动时刻往前 2 分钟）。更早的历史消息不会回复，避免一开机就把旧帖回一遍。这个时间写进状态文件后不再前移，所以重启不会把停机期间的新消息漏掉；已经处理过的消息 id 会去重。

## 安全

- 访问令牌和刷新令牌只进 `var/data/token_cache.json`。
- 日志过滤器会抹掉 `access_token`、`refresh_token`、`device_code`、`client_secret`、`Bearer` 和 JWT 样子的字符串。
- 设备码登录只打印 MSAL 给人类看的说明、验证码和链接，不打印 `device_code`。
- `config.json` 和整个 `var/` 都在 `.gitignore` 里。

## 当前限制

- 守护进程不生成任务正文，也不连接本地或在线模型。拆分、实现、测试、审核和汇总都要由各台 VM 上的 Muse 阅读 inbox 后自己完成。
- 根消息每轮只拉一页。回复只拉 `lastModifiedDateTime` 晚于游标的根消息，以及本机最近参与、仍在回看窗口内的 thread（有上限）。更老、且本机没参与过的回复里的 @ 会暂时看不到。
- 意图靠关键词（中文：组长 / 组员；英文：leader / member），并且绑到每个 @ 对象就近的角色词。对不上具体的人时，一句里同时出现两个角色会直接忽略。
- 频道成员来自 `GET /teams/{team-id}/channels/{channel-id}/members`，用的是 Azure AD `userId`，不是成员关系 id。没有 `userId` 的成员会被跳过。
- 启动时会先读每个配置频道。读到 403 或 404 会直接退出，并提示检查管理员同意和团队成员身份，不会打印就绪。
- 单次邀请最多 @ 20 人，多出来的会分成下一条回复。
- `Retry-After` 最长按 15 分钟计，避免异常响应把头挂住。
- 每成功发出一条邀请就写盘。发送被永久拒绝时保留已经记下的角色。429 重试不会把已经邀请过的人再 @ 一遍。
- 需要本机能访问 `login.microsoftonline.com` 和 `graph.microsoft.com`。

## 还需要人类在真实 Teams 上确认的事

- 设备码登录、管理员同意，以及多个真实频道里的 @，测试替身覆盖不到。
- 每台 VM 各自登录自己的 Muse 账号并轮询同一批频道后，名册才会从认领消息里对齐。
- 超时催办的措辞由组长 Muse 自己发，守护进程只把超时写进 inbox。

## 开发

```bash
bash scripts/setup.sh
.venv/bin/pytest
```

测试不需要真实租户，Graph 全部是假的。



## Discord 通道（可选）

人类只在 Discord 开发者后台建 Application、开 Message Content Intent、复制 token、用邀请链接把 bot 拉进服务器。**不必登录 Muse 的电脑改文件**。

Muse 用安全输入收取 token 后运行：

```bash
bash scripts/muse.sh discord-apply    # 从环境变量写入 config.json，不打印密钥
bash scripts/muse.sh discord-list     # 列出服务器和频道名称，供选择
bash scripts/muse.sh discord          # 启动 Gateway
```

`discord-apply` 读取 `MUSE_DISCORD_TOKEN`、`MUSE_DISCORD_GUILD`、`MUSE_DISCORD_CHANNEL`。人类说出服务器名和频道名后，由 Muse 写入对应编号。
