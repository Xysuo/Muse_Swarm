# AGENTS.md

这份文件给在本仓库、尤其是新 Muse VM 上动手的 AI 助理看。人类快速入门见 [README.md](README.md)。文件名是复数 `AGENTS.md`（不是 `Agent.md`），用普通 Markdown，没有强制字段。

## 项目是什么

Muse Swarm 让一台自带云端 Linux VM 的 Muse，用自己的 Microsoft 365 账号接入 Teams。当前这一步只做单台最小闭环：自动前置自检、设备码登录与 `/me` 验活、后台轮询、在频道里用真正的 `@` 认领组长或组员、按 thread 隔离并设轮次上限。任务拆解、催办、汇总交付还没做，不要假装已经实现。

实例之间不能直接通信，协作只走 Teams 频道消息。

## 自动化流程

先把能自动做的做完，再向人类要凭据或配置。

1. 在仓库根目录运行 `bash scripts/setup.sh`。它会创建 `.venv`、安装依赖（含测试依赖）、建好权限为 `700` 的 `var/data`、`var/logs`、`var/state`，若还没有 `config.json` 就从 `config.example.json` 复制一份（权限 `600`），然后跑本地自检。
2. 自检检查 Python 3.9+、`msal` / `requests` / 本包能否导入、运行目录是否可写且为 `700`、能否访问 `login.microsoftonline.com` 和 `graph.microsoft.com`。配置没填完只会给出提示，不会让自检失败。
3. 自检通过后，把下面「需要人类做的事」原样转告用户，等他们完成后再继续。不要跳过，也不要编造脚本里不存在的命令或配置项。
4. 配置里至少有 `client_id` 和 `tenant_id` 之后，运行 `bash scripts/muse.sh login`，把终端里的验证码和链接转给用户。
5. 还不知道 `team_id` / `channel_id` 时，登录成功后运行 `bash scripts/muse.sh teams`，把打印出的编号请用户确认后写入 `config.json`（也可用环境变量 `MUSE_TEAM_ID`、`MUSE_CHANNEL_ID`）。
6. 频道写好后运行 `bash scripts/muse.sh start`。只有看到「已就绪，可以去 Teams 频道认领身份了」才代表轮询已起来，并且每个配置频道都真正读到了消息。然后再告诉用户如何在频道里 `@` 认领。

其他已有命令：`bash scripts/muse.sh status`、`stop`、`foreground`（前台跑，日志打在终端）、`check`（再跑一遍自检）。登录、列团队、跑守护进程也可以用 `.venv/bin/python -m muse_swarm login|teams|run`，不要发明别的子命令。

## 需要人类做的事

`setup.sh` 不会代为注册 Entra 应用，也不会替用户填密钥。请把下面这段直接转述给用户（可按对方已完成的步骤删减）：

---

本地环境已经准备好了。接下来需要你在 Microsoft Entra 里完成应用注册，并把编号填进这台 VM 的 `config.json`：

1. 打开 [Entra 管理中心](https://entra.microsoft.com/) → 应用注册 → 新注册。名称随意；账户类型建议选「仅此组织目录中的帐户」。重定向 URI 可以先空着。
2. 记下「应用程序(客户端) ID」和「目录(租户) ID」。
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
6. 把 `client_id`、`tenant_id` 填进仓库根目录的 `config.json`。`team_id` 和 `channel_id`（形如 `19:...@thread.tacv2`）如果已经知道也可以一起填；不知道的话，等这台 Muse 登录后再运行 `bash scripts/muse.sh teams` 查询。
7. 建议在 `owners` 里填上你自己的 Microsoft 365 用户 id（Azure AD 对象 id，JSON 数组）。填了之后，只有名单里的人能在频道里指派组长；留空则任何人类都可以指派。
8. 把这台 Muse 自己的 Microsoft 365 账号加入目标团队，否则读不到频道消息。

填好后告诉我，我再发起登录。

---

`client_id`、`tenant_id`、`team_id`、`channel_id`、`owners` 也可分别用环境变量 `MUSE_CLIENT_ID`、`MUSE_TENANT_ID`、`MUSE_TEAM_ID`、`MUSE_CHANNEL_ID`、`MUSE_OWNERS`（逗号分隔）覆盖。单租户不要把 `tenant_id` 填成 `common`。`offline_access` 不用写进配置，MSAL 会自己加上。

## 登录时对用户说什么

运行 `bash scripts/muse.sh login` 后，终端会打印 MSAL 给人类看的说明，以及：

```text
验证码: <user_code>
链接: <verification_uri>
```

请把**验证码和链接原样**转给用户，并说明：用**这台 Muse 自己的** Microsoft 365 账号打开该链接、输入验证码完成登录。不要改写、缩短或「总结」验证码。登录成功后会打印「验活成功」以及 `/me` 的显示名、UPN 和用户 id，可以把显示名和 id 告诉用户，方便他们填写 `owners` 或核对账号。

**不要**向用户转述或打印 `access_token`、`refresh_token`、`id_token`、`device_code`（设备码流程里的秘密字段，不是给人类看的验证码）、`client_secret`、Bearer 头，或 `var/data/token_cache.json` 的内容。这些也不要写进聊天、日志或提交。

## 查团队和频道 ID

```bash
bash scripts/muse.sh teams
```

输出形如「团队: 名称  team_id=…」和「频道: 名称  channel_id=…」。把编号请用户确认后写入 `config.json`。若提示尚未登录，先跑 `login`。若读取失败，告知用户检查是否已管理员同意 `Team.ReadBasic.All` 与 `Channel.ReadBasic.All`，以及该账号是否已加入团队。打印「当前账号没有加入任何团队。」时，请用户先把这个账号加进目标团队。

## 启动后如何认领

`bash scripts/muse.sh start` 会在后台启动轮询（默认约 15 秒一轮）。只有探测每个配置频道都读成功后，才会出现：

```text
已就绪，可以去 Teams 频道认领身份了
```

看到这句后再转告用户（可直接转述）：

---

已经就绪。请在目标 Teams 频道里用客户端的 @ 选人（不要只在正文里打名字），例如：

`@这台 Muse 在本频道担任组长`

也认「担任组长」「你是本频道的组长」，以及英文 `please act as the leader`、`be the leader`。被邀请的 Muse 被 @ 并看到「担任组员」后会回复认领。一句里可以分别指派，例如 `@A 担任组长，@B @C 担任组员`。

---

若 `start` 失败并打印「无法读取频道消息」，先不要说已经就绪，按下面的 403/404 处理。

## 常见错误：要告诉用户什么

- **启动或运行中出现 403/404，或「无法读取频道消息」**：请用户检查管理员是否已同意 `ChannelMessage.Read.All`（拉成员失败时还有 `ChannelMember.Read.All`），以及本 Muse 账号是否已是该团队成员、`team_id` / `channel_id` 是否填对。`scripts/muse.sh start` 遇到读频道失败会直接退出，不会打印就绪。
- **发送消息被拒绝**：角色可能已经记下。请用户检查管理员是否已同意 `ChannelMessage.Send`。
- **NeedsLogin /「尚未登录或登录已失效」/「请重新运行 scripts/muse.sh login」**：告诉用户登录已失效，然后重新跑 `bash scripts/muse.sh login`，再次把验证码和链接转给用户。守护进程遇到这种情况会退出，不会自己弹出设备码。
- **429**：程序会按响应头 `Retry-After` 等待（最长按 15 分钟计）后重试。先观察，不必让用户立刻改配置；若反复被限流，再建议减少同时盯同一频道的 Muse 数量，或适当增大 `poll_interval_seconds`（最小 5）/ `min_request_interval_seconds`。
- **5xx 或短暂网络错误**：守护进程会指数退避后重试。`/me` 在启动时最多试几次，仍失败会退出并打印「无法连接 Graph」。
- **缺少 `client_id` / `tenant_id`**：提示用户编辑 `config.json`，并指向 README 里的 Entra 应用注册说明。
- **缺少 `team_id` / `channel_id`**：提示登录后运行 `bash scripts/muse.sh teams`，再写入 `config.json`。

## 安全规则

- 令牌只允许落在 `var/data/token_cache.json`（文件权限 `600`，目录 `700`）。`config.json` 和整个 `var/` 已在 `.gitignore` 中，不要把它们提交进仓库。
- 日志过滤器会抹掉 `access_token`、`refresh_token`、`id_token`、`device_code`、`client_secret`、Bearer 和 JWT 样子的字符串。不要绕过它，也不要在排障时把原始令牌贴出来。
- 不要在聊天、截图说明或提交信息里粘贴秘密。给用户看的只有设备码登录的验证码、链接，以及验活后的显示名和用户 id。

## 开发规范

- 改代码后在仓库根目录运行 `.venv/bin/pytest`（需要的话先跑 `bash scripts/setup.sh`）。测试不访问真实租户，Graph 全部是假的。
- 提交信息用中文简短说明即可。
- **不要**在提交里加入 `Co-authored-by`、`Signed-off-by` 里的 AI 身份，或任何 Cursor / Agent / AI 署名。
