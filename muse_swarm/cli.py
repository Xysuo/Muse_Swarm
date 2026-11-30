"""Command line for one Muse VM."""

from __future__ import annotations

import argparse
import signal
import sys

from muse_swarm.auth import Authenticator, LoginError, NeedsLogin
from muse_swarm.config import add_channel, load_settings, remove_channel
from muse_swarm.graph import GraphClient
from muse_swarm.graph import ClientError
from muse_swarm.handler import Handler, describe_message
from muse_swarm.mentions import escape_html
from muse_swarm.instance import InstanceLock
from muse_swarm.ops import (
    OpsError,
    Runtime,
    format_roster,
    format_standup,
    parse_sub_spec,
    resolve_channel,
    role_assign,
    send,
    task_ack,
    task_assign,
    task_blocked,
    task_close,
    task_deliver,
    task_progress,
    task_refuse,
    task_report,
    task_request,
    task_review,
    task_show,
    task_split,
)
from muse_swarm.logging_setup import configure_logging, get_logger
from muse_swarm.poller import Poller
from muse_swarm.secure import prepare_runtime_dirs
from muse_swarm.selfcheck import run_checks
from muse_swarm.state import StateStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="muse-swarm", description="单台 Muse VM 的 Teams 频道协同底座")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="检查 Python、依赖、目录和网络")
    sub.add_parser("login", help="设备码登录并调用 Graph /me 验活")
    sub.add_parser("teams", help="列出已加入的团队和频道编号")
    sub.add_parser("run", help="启动轮询守护进程")
    sub.add_parser("discord", help="以 Discord Gateway 模式运行")
    sub.add_parser("discord-apply", help="从环境变量写入 Discord 配置（不打印密钥）")
    sub.add_parser("discord-list", help="列出已加入的服务器和频道名称")
    authors = sub.add_parser("discord-authors", help="list recent human authors for owners")
    authors.set_defaults(func=cmd_discord_authors)
    _add_work_parsers(sub)
    return parser





def cmd_discord_apply(args: argparse.Namespace) -> int:
    """Write Discord settings from env into config.json. Never print the token."""
    import json
    import os
    from pathlib import Path

    path = Path(os.environ.get("MUSE_CONFIG") or "config.json")
    data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    token = (os.environ.get("MUSE_DISCORD_TOKEN") or "").strip()
    token_file = (os.environ.get("MUSE_DISCORD_TOKEN_FILE") or "").strip()
    if not token and token_file:
        tf = Path(token_file)
        if tf.is_file():
            token = tf.read_text(encoding="utf-8").strip()
            try:
                tf.unlink()
            except OSError:
                pass
    # Strip "Bot " prefix if the human pasted it.
    if token.lower().startswith("bot "):
        token = token[4:].strip()
    # Reject obvious surrogates / placeholders from connector vaults.
    if token and (len(token) < 40 or "surrogate" in token.lower() or token.startswith("{{")):
        print("token 看起来是占位符而不是 Discord bot token。请让人类在私聊贴原值。", file=sys.stderr)
        return 1
    guild = (os.environ.get("MUSE_DISCORD_GUILD") or "").strip()
    channel = (os.environ.get("MUSE_DISCORD_CHANNEL") or "").strip()
    if token:
        data["discord_token"] = token
        data["platform"] = "discord"
    if guild:
        data["discord_guild_id"] = guild
    if channel and guild:
        channels = data.get("channels") or []
        channels = [c for c in channels if not (isinstance(c, dict) and c.get("channel_id") == channel)]
        channels.append({"team_id": guild, "channel_id": channel})
        data["channels"] = channels
    elif channel:
        data.setdefault("channels", [])
        if data["channels"]:
            data["channels"][0]["channel_id"] = channel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.chmod(path, 0o600)
    print("已写入 config.json（不打印具体值）")
    return 0


def cmd_discord_list(args: argparse.Namespace) -> int:
    """List guilds and text channels by name so the human can pick."""
    from muse_swarm.discord_client import DiscordClient

    settings = load_settings()
    if not settings.discord_token:
        print("缺少 discord_token。先用安全输入设置 MUSE_DISCORD_TOKEN，再运行 discord-apply。", file=sys.stderr)
        return 1
    client = DiscordClient(settings.discord_token)
    try:
        guilds = client.list_joined_teams()
    except Exception as exc:
        print(f"读取服务器失败：{exc}", file=sys.stderr)
        return 1
    if not guilds:
        print("当前 bot 没有加入任何服务器。请先用邀请链接把 bot 拉进目标服务器。")
        return 0
    for g in guilds:
        print(f"服务器: {g['displayName']}  guild_id={g['id']}")
        try:
            channels = client.list_channels(g["id"])
        except Exception as exc:
            print(f"  频道读取失败：{exc}")
            continue
        for c in channels:
            print(f"  频道: {c['displayName']}  channel_id={c['id']}")
    return 0


def cmd_discord_authors(args: argparse.Namespace) -> int:
    """List recent human authors in the configured channel so the human can be added to owners."""
    from muse_swarm.discord_client import DiscordClient

    settings = load_settings()
    if not settings.discord_token or not settings.channels:
        print("缺少 discord_token 或频道。先完成 discord-apply。", file=sys.stderr)
        return 1
    client = DiscordClient(settings.discord_token)
    me = client.get_me()
    self_id = str(me.get("id") or "")
    ref = settings.channels[0]
    try:
        messages = client.list_messages(ref.team_id, ref.channel_id, top=50)
    except Exception as exc:
        print(f"读取消息失败：{exc}", file=sys.stderr)
        return 1
    seen: dict[str, str] = {}
    for msg in messages:
        author = (msg.get("from") or {}).get("user") or {}
        uid = str(author.get("id") or "")
        name = str(author.get("displayName") or uid)
        if not uid or uid == self_id:
            continue
        # Skip other bots by checking if the raw had bot flag; normalized doesn't carry it,
        # so we just list unique non-self authors.
        seen.setdefault(uid, name)
    if not seen:
        print("频道里还没有其他人类发言。请让人类在频道发一条消息，再运行一次。")
        return 0
    print("最近发言的人（可写入 owners）：")
    for uid, name in seen.items():
        print(f"  {name}  id={uid}")
    print("把选中的 id 设到环境变量 MUSE_OWNERS 后运行：bash scripts/muse.sh discord-apply")
    print("或直接编辑 config.json 的 owners 数组。")
    return 0


def cmd_discord(args: argparse.Namespace) -> int:
    """Run with Discord Gateway instead of Teams polling."""
    from muse_swarm.discord_client import DiscordClient
    from muse_swarm.discord_runner import DiscordRunner
    from muse_swarm.handler import Handler
    from muse_swarm.state import StateStore

    settings = load_settings()
    if settings.platform != "discord" and not settings.discord_token:
        print("未配置 Discord。请在 config.json 设置 platform=discord 和 discord_token，或设置环境变量 MUSE_DISCORD_TOKEN。", file=sys.stderr)
        return 1
    if not settings.discord_token:
        print("缺少 discord_token / MUSE_DISCORD_TOKEN", file=sys.stderr)
        return 1
    prepare_runtime_dirs(settings.data_dir)
    configure_logging(settings.log_path)
    state = StateStore(settings.state_path)
    client = DiscordClient(
        settings.discord_token,
        guild_id=settings.discord_guild_id,
    )
    handler = Handler(
        graph=client,
        state=state,
        self_id="",
        guard=settings.guard,
        owners=set(settings.owners),
        wake_command=settings.wake_command,
    )
    runner = DiscordRunner(settings, client, handler, state)
    def _stop(*_a: object) -> None:
        runner.request_stop()
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    runner.run()
    return 0


def cmd_upload(args: argparse.Namespace) -> int:
    from pathlib import Path
    path = Path(args.path)
    if not path.is_file():
        print(f"文件不存在：{path}", file=sys.stderr)
        return 1
    settings = load_settings()
    prepare_runtime_dirs(settings.data_dir)
    team_id, channel_id = resolve_channel(settings, args.team, args.channel)
    settings.require_app()
    graph = _graph(settings, Authenticator(settings))
    name = args.name or path.name
    content = path.read_bytes()
    try:
        item = graph.upload_channel_file(team_id, channel_id, name, content)
    except Exception as exc:
        print(f"上传失败：{exc}", file=sys.stderr)
        return 1
    web_url = str(item.get("webUrl") or "")
    print(f"已上传：{name}")
    if web_url:
        print(web_url)
    text = (args.text or "").strip()
    if text or web_url:
        body = text
        if web_url:
            body = (body + "\n" if body else "") + web_url
        html = "<div>" + escape_html(body).replace("\n", "<br>") + "</div>"
        if args.reply:
            graph.send_reply(team_id, channel_id, args.reply, html)
            print("已在线程回复链接")
        elif text:
            graph.send_message(team_id, channel_id, html)
            print("已发频道消息")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "check":
        result = run_checks()
        for line in result.lines:
            print(line)
        return 1 if result.failures else 0
    if args.command == "channels":
        return _channels_command(args)
    if args.command in {"inbox", "roster", "standup", "upload", "task", "send", "role", "resync", "debug-message"}:
        return _work_command(args)
    try:
        if args.command == "login":
            return login()
        if args.command == "teams":
            return list_teams()
        if args.command == "discord-apply":
            return cmd_discord_apply(args)
        if args.command == "discord-list":
            return cmd_discord_list(args)
        if args.command == "discord-authors":
            return cmd_discord_authors(args)
        if args.command == "discord":
            return cmd_discord(args)
        if args.command == "run":
            return run_daemon()
    except LoginError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    parser.print_help()
    return 2


def login() -> int:
    settings = load_settings()
    settings.require_app()
    prepare_runtime_dirs(settings.data_dir)
    configure_logging(settings.log_path)
    authenticator = Authenticator(settings)
    try:
        authenticator.login_device_code()
    except LoginError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    graph = _graph(settings, authenticator)
    try:
        me = graph.get_me()
    except Exception as exc:
        print(f"令牌已保存，但 /me 验活失败：{exc}", file=sys.stderr)
        return 1
    name = me.get("displayName") or ""
    upn = me.get("userPrincipalName") or ""
    print(f"验活成功：{name} <{upn}> ({me.get('id')})")
    return 0


def list_teams() -> int:
    settings = load_settings()
    settings.require_app()
    prepare_runtime_dirs(settings.data_dir)
    configure_logging(settings.log_path)
    authenticator = Authenticator(settings)
    graph = _graph(settings, authenticator)
    try:
        teams = graph.list_joined_teams()
    except NeedsLogin as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"读取团队失败：{exc}", file=sys.stderr)
        print("请确认已管理员同意 Team.ReadBasic.All 与 Channel.ReadBasic.All。", file=sys.stderr)
        return 1
    if not teams:
        print("当前账号没有加入任何团队。")
        return 0
    for team in teams:
        team_id = team.get("id")
        print(f"团队: {team.get('displayName')}  team_id={team_id}")
        try:
            channels = graph.list_channels(str(team_id))
        except Exception as exc:
            print(f"  频道列表读取失败：{exc}")
            continue
        for channel in channels:
            print(f"  频道: {channel.get('displayName')}  channel_id={channel.get('id')}")
    return 0


def run_daemon() -> int:
    settings = load_settings()
    settings.require_channels()
    prepare_runtime_dirs(settings.data_dir)
    configure_logging(settings.log_path)
    authenticator = Authenticator(settings)
    try:
        authenticator.access_token()
    except NeedsLogin as exc:
        print(str(exc), file=sys.stderr)
        return 1
    lock = InstanceLock(settings.data_dir / "muse.lock")
    lock.acquire()
    logger = get_logger()
    logger.info(
        "启动轮询，间隔 %ss，频道数 %s，数据目录 %s",
        settings.poll_interval_seconds,
        len(settings.channels),
        settings.data_dir,
    )
    graph = _graph(settings, authenticator)
    state = StateStore(settings.state_path, timeout_seconds=settings.guard.thread_timeout_seconds)
    channel_owners = {
        (channel.team_id, channel.channel_id): set(channel.owners)
        for channel in settings.channels
        if channel.owners
    }
    handler = Handler(
        graph=graph,
        state=state,
        self_id="",
        guard=settings.guard,
        owners=set(settings.owners),
        channel_owners=channel_owners,
        wake_command=settings.wake_command,
    )
    poller = Poller(settings, graph, handler, state)
    try:
        return poller.run()
    except (NeedsLogin, LoginError) as exc:
        print(str(exc), file=sys.stderr)
        return 1


def _graph(settings, authenticator: Authenticator) -> GraphClient:
    def provider(force_refresh: bool = False) -> str:
        return authenticator.access_token(force_refresh=force_refresh)

    return GraphClient(settings.graph_base, provider)


def _client(settings):
    """Return the platform client. Discord uses DiscordClient; Teams uses Graph."""
    if getattr(settings, "platform", "teams") == "discord" and settings.discord_token:
        from muse_swarm.discord_client import DiscordClient
        return DiscordClient(settings.discord_token, guild_id=settings.discord_guild_id)
    settings.require_app()
    return _graph(settings, Authenticator(settings))


def _add_channel_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--team", default="")
    parser.add_argument("--channel", default="")


def _add_work_parsers(sub: argparse._SubParsersAction) -> None:
    inbox = sub.add_parser("inbox", help="列出或确认收件箱事件")
    _add_channel_flags(inbox)
    inbox.add_argument("--ack", default="")

    roster = sub.add_parser("roster", help="查看本频道 role 名册")
    standup = sub.add_parser("standup", help="生成并可选发布团队状态")
    _add_channel_flags(standup)
    standup.add_argument("--post", action="store_true", help="把状态发到频道")
    _add_channel_flags(roster)

    role = sub.add_parser("role", help="组长查看或分配组员 role")
    role_sub = role.add_subparsers(dest="role_cmd", required=True)
    role_list = role_sub.add_parser("list")
    _add_channel_flags(role_list)
    role_assign_parser = role_sub.add_parser("assign")
    _add_channel_flags(role_assign_parser)
    role_assign_parser.add_argument("who", help="用户 id 或显示名")
    role_assign_parser.add_argument("role")
    role_assign_parser.add_argument("--specialty", default="")

    task = sub.add_parser("task", help="拆分、派发、回报、交付或关闭任务")
    task_sub = task.add_subparsers(dest="task_cmd", required=True)
    show = task_sub.add_parser("show")
    _add_channel_flags(show)
    show.add_argument("task_id", nargs="?", default="")
    split = task_sub.add_parser("split")
    _add_channel_flags(split)
    split.add_argument("task_id")
    split.add_argument("--sub", action="append", default=[])
    assign = task_sub.add_parser("assign")
    _add_channel_flags(assign)
    assign.add_argument("task_id")
    assign.add_argument("sub_id")
    assign.add_argument("--to", required=True)
    ack = task_sub.add_parser("ack")
    _add_channel_flags(ack)
    ack.add_argument("task_id")
    ack.add_argument("sub_id")
    ack.add_argument("--text", default="")
    progress = task_sub.add_parser("progress")
    _add_channel_flags(progress)
    progress.add_argument("task_id")
    progress.add_argument("sub_id")
    progress.add_argument("--text", required=True)
    blocked = task_sub.add_parser("blocked")
    _add_channel_flags(blocked)
    blocked.add_argument("task_id")
    blocked.add_argument("sub_id")
    blocked.add_argument("--reason", required=True)
    blocked.add_argument("--need", required=True)
    blocked.add_argument("--mention", action="append", default=[])
    blocked_place = blocked.add_mutually_exclusive_group()
    blocked_place.add_argument("--new", action="store_true", help="新开一条频道消息，默认")
    blocked_place.add_argument("--reply", action="store_true", help="改回原任务线程")
    request = task_sub.add_parser("request")
    _add_channel_flags(request)
    request.add_argument("task_id")
    request.add_argument("sub_id")
    request.add_argument("--to", required=True)
    request.add_argument("--text", required=True)
    report = task_sub.add_parser("report")
    _add_channel_flags(report)
    report.add_argument("task_id")
    report.add_argument("sub_id")
    report.add_argument("--text", required=True)
    report_place = report.add_mutually_exclusive_group()
    report_place.add_argument("--new", action="store_true", help="新开一条频道消息，默认")
    report_place.add_argument("--reply", action="store_true", help="改回原任务线程")
    refuse = task_sub.add_parser("refuse")
    _add_channel_flags(refuse)
    refuse.add_argument("task_id")
    refuse.add_argument("sub_id")
    refuse.add_argument("--reason", required=True)
    review = task_sub.add_parser("review")
    _add_channel_flags(review)
    review.add_argument("task_id")
    review.add_argument("sub_id")
    review.add_argument("--text", required=True)
    deliver = task_sub.add_parser("deliver")
    _add_channel_flags(deliver)
    deliver.add_argument("task_id")
    deliver.add_argument("--text", required=True)
    deliver_place = deliver.add_mutually_exclusive_group()
    deliver_place.add_argument("--new", action="store_true", help="新开一条频道消息交给人类，默认")
    deliver_place.add_argument("--reply", action="store_true", help="在原线程 @ 人类")
    close = task_sub.add_parser("close")
    _add_channel_flags(close)
    close.add_argument("task_id")

    upload_parser = sub.add_parser("upload", help="上传文件到频道文件库")
    _add_channel_flags(upload_parser)
    upload_parser.add_argument("path", help="本地文件路径")
    upload_parser.add_argument("--name", default="", help="上传后的文件名，默认用本地文件名")
    upload_parser.add_argument("--text", default="", help="上传后在频道发一条带链接的消息")
    upload_parser.add_argument("--reply", default="", help="把链接消息回复到这个线程")

    send_parser = sub.add_parser("send", help="按 Muse 写好的正文发送回复或新消息")
    _add_channel_flags(send_parser)
    mode = send_parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--reply", default="", help="回复所在线程的根消息 id")
    mode.add_argument("--new", action="store_true", help="发一条新的频道消息")
    send_parser.add_argument("--text", required=True)
    send_parser.add_argument("--mention", action="append", default=[])
    send_parser.add_argument("--source", default="", help="新消息引用的来源线程 id")

    debug_message = sub.add_parser("debug-message", help="打印一条消息的 mentions、标记和判定，不发消息")
    _add_channel_flags(debug_message)
    debug_message.add_argument("message_id")
    debug_message.add_argument("--thread", default="", help="这条回复所在的根消息 id；不填则把 id 当根消息并带上回复")

    resync = sub.add_parser("resync", help="按时间窗口回补频道消息和回复，已处理的不重复写入")
    _add_channel_flags(resync)
    resync.add_argument("--since", default="15m", help="向前回补多久，例如 30m、2h、90s")

    channels = sub.add_parser("channels", help="查看或修改频道列表")
    channel_sub = channels.add_subparsers(dest="channels_cmd", required=True)
    channel_sub.add_parser("list")
    add = channel_sub.add_parser("add")
    add.add_argument("team_id")
    add.add_argument("channel_id")
    add.add_argument("--owner", action="append", default=[])
    remove = channel_sub.add_parser("remove")
    remove.add_argument("team_id")
    remove.add_argument("channel_id")


def _channels_command(args: argparse.Namespace) -> int:
    settings = load_settings()
    path = settings.config_path
    if path is None:
        print("还没有配置文件路径。", file=sys.stderr)
        return 1
    if args.channels_cmd == "list":
        if not settings.channels:
            print("没有配置频道。")
            return 0
        for channel in settings.channels:
            owners = ",".join(channel.owners) if channel.owners else "-"
            print(f"team_id={channel.team_id} channel_id={channel.channel_id} owners={owners}")
        return 0
    if args.channels_cmd == "add":
        owners = tuple(item.strip() for item in args.owner if item.strip())
        add_channel(path, args.team_id, args.channel_id, owners)
        print(f"已添加 team_id={args.team_id} channel_id={args.channel_id}")
        return 0
    if args.channels_cmd == "remove":
        removed = remove_channel(path, args.team_id, args.channel_id)
        print("已移除" if removed else "没有这一个频道")
        return 0 if removed else 1
    return 2


def _work_command(args: argparse.Namespace) -> int:
    try:
        settings = load_settings()
        prepare_runtime_dirs(settings.data_dir)
        state = StateStore(settings.state_path, timeout_seconds=settings.guard.thread_timeout_seconds)
        self_id = str(state.data.get("self_id") or "")
        if not self_id:
            raise OpsError("还不知道本机账号。请先 login 并 start，让守护进程记下自己的 id。")
        task_id = str(getattr(args, "task_id", "") or getattr(args, "task", "") or "")
        team_id, channel_id = resolve_channel(
            settings, args.team, args.channel, state=state, task_id=task_id
        )
        graph = None
        needs_graph = args.command in {"send", "resync", "debug-message", "standup", "upload"} or (
            args.command == "task" and args.task_cmd != "show"
        ) or (args.command == "role" and args.role_cmd == "assign")
        if needs_graph:
            graph = _client(settings)
        runtime = Runtime(settings, state, graph, self_id)
        if args.command == "inbox":
            return _inbox_command(runtime, team_id, channel_id, args.ack)
        if args.command == "roster":
            _print_roster(runtime, team_id, channel_id)
            return 0
        if args.command == "standup":
            board = format_standup(runtime, team_id, channel_id)
            print(board)
            if args.post:
                from muse_swarm.ops import send as ops_send
                ops_send(runtime, team_id, channel_id, board, [], "new")
                print("已发到频道")
            return 0
        if args.command == "role":
            if args.role_cmd == "list":
                _print_roster(runtime, team_id, channel_id)
                return 0
            if args.role_cmd == "assign":
                role_assign(runtime, team_id, channel_id, args.who, args.role, args.specialty)
                print(f"已分配 {args.who} role={args.role}")
                return 0
        if args.command == "task":
            return _task_command(runtime, team_id, channel_id, args)
        if args.command == "resync":
            return _resync_command(runtime, _parse_since(args.since))
        if args.command == "debug-message":
            return _debug_message_command(runtime, team_id, channel_id, args.message_id, args.thread)
        if args.command == "upload":
            return cmd_upload(args)
        if args.command == "send":
            from muse_swarm.ops import send
            people = _parse_mentions(args.mention)
            mode = "reply" if args.reply else "new"
            send(
                runtime,
                team_id,
                channel_id,
                args.text,
                people,
                mode,
                root_id=args.reply or "",
                source=args.source,
            )
            return 0
    except OpsError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except LoginError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    return 2


def _print_roster(runtime: Runtime, team_id: str, channel_id: str) -> None:
    for person in format_roster(runtime, team_id, channel_id):
        specialty = person.get("specialty") or ""
        intent = person.get("intent") or ""
        extra = f" 专长：{specialty}" if specialty else ""
        if intent:
            extra += f" 意向={intent}"
        print(f"{person.get('id')} {person.get('displayName')} role={person.get('role') or '-'}{extra}")


def _parse_since(text: str) -> int:
    raw = (text or "").strip().lower()
    if not raw:
        raise OpsError("请用 30m、2h 或 90s 表示回补窗口")
    unit = 1
    if raw.endswith("ms"):
        raise OpsError("请用 30m、2h 或 90s 表示回补窗口")
    if raw.endswith("h"):
        unit = 3600
        raw = raw[:-1]
    elif raw.endswith("m"):
        unit = 60
        raw = raw[:-1]
    elif raw.endswith("s"):
        unit = 1
        raw = raw[:-1]
    try:
        value = float(raw)
    except ValueError as exc:
        raise OpsError("请用 30m、2h 或 90s 表示回补窗口") from exc
    seconds = int(value * unit)
    if seconds <= 0:
        raise OpsError("请用 30m、2h 或 90s 表示回补窗口")
    return seconds


def _debug_message_command(
    runtime: Runtime,
    team_id: str,
    channel_id: str,
    message_id: str,
    thread_id: str,
) -> int:
    graph = runtime.graph
    self_id = runtime.self_id
    try:
        if thread_id:
            messages = [graph.get_reply(team_id, channel_id, thread_id, message_id)]
        else:
            root = graph.get_channel_message(team_id, channel_id, message_id)
            messages = [root]
            messages.extend(graph.list_replies(team_id, channel_id, message_id))
    except ClientError as exc:
        raise OpsError(f"读不到这条消息：{exc}") from exc
    except AttributeError as exc:
        raise OpsError("当前 Graph 客户端不能按 id 读取消息") from exc
    for item in messages:
        if not isinstance(item, dict):
            continue
        print(describe_message(item, self_id))
        print("---")
    return 0


def _resync_command(runtime: Runtime, since_seconds: int) -> int:
    channel_owners = {
        (channel.team_id, channel.channel_id): set(channel.owners)
        for channel in runtime.settings.channels
        if channel.owners
    }
    handler = Handler(
        graph=runtime.graph,
        state=runtime.state,
        self_id=runtime.self_id,
        guard=runtime.settings.guard,
        owners=set(runtime.settings.owners),
        channel_owners=channel_owners,
        wake_command=runtime.settings.wake_command,
    )
    count = Poller(runtime.settings, runtime.graph, handler, runtime.state).poll_once(
        replay_seconds=since_seconds
    )
    print(f"已补读 {count} 条")
    return 0


def _inbox_command(runtime: Runtime, team_id: str, channel_id: str, ack: str) -> int:
    inbox = runtime.inbox()
    if ack:
        if not inbox.ack(ack):
            raise OpsError("没有这个收件箱事件")
        print(f"已确认 {ack}")
        return 0
    events = inbox.list_events(team_id=team_id, channel_id=channel_id)
    if not events:
        print("收件箱是空的。")
        return 0
    for event in events:
        print(
            f"{event.get('id')} {event.get('kind')} "
            f"team={event.get('team_id')} channel={event.get('channel_id')} "
            f"task={event.get('task_id')} {event.get('text') or ''}"
        )
    return 0


def _task_command(runtime: Runtime, team_id: str, channel_id: str, args: argparse.Namespace) -> int:
    if args.task_cmd == "show":
        tasks = task_show(runtime, team_id, channel_id, args.task_id)
        if not tasks:
            print("没有任务。")
            return 0
        for task in tasks:
            print(f"任务 {task.get('id')} 状态 {task.get('status')} 下单人 {task.get('requester_id') or '-'}")
            for sub in task.get("subtasks") or []:
                deps = ",".join(sub.get("depends_on") or []) or "-"
                extra = ""
                if sub.get("acked_at"):
                    extra += f" acked_at={sub.get('acked_at')}"
                if sub.get("last_progress"):
                    extra += f" 进度={sub.get('last_progress')}"
                if sub.get("blocked_reason"):
                    extra += f" 阻塞={sub.get('blocked_reason')}"
                    if sub.get("blocked_need"):
                        extra += f" 需要={sub.get('blocked_need')}"
                print(
                    f"- {sub.get('id')} {sub.get('title')} role={sub.get('role')} "
                    f"status={sub.get('status')} assignee={sub.get('assignee_id') or '-'} 依赖={deps}{extra}"
                )
        return 0
    if args.task_cmd == "split":
        task_split(runtime, team_id, channel_id, args.task_id, [parse_sub_spec(item) for item in args.sub])
        print(f"已记录任务 {args.task_id} 的子任务")
        return 0
    if args.task_cmd == "assign":
        task_assign(runtime, team_id, channel_id, args.task_id, args.sub_id, args.to)
        print(f"已派发 {args.task_id} {args.sub_id}")
        return 0
    if args.task_cmd == "ack":
        task_ack(runtime, team_id, channel_id, args.task_id, args.sub_id, args.text)
        print(f"已确认接到 {args.task_id} {args.sub_id}")
        return 0
    if args.task_cmd == "progress":
        task_progress(runtime, team_id, channel_id, args.task_id, args.sub_id, args.text)
        print(f"已记下进度 {args.task_id} {args.sub_id}")
        return 0
    if args.task_cmd == "blocked":
        task_blocked(
            runtime,
            team_id,
            channel_id,
            args.task_id,
            args.sub_id,
            args.reason,
            args.need,
            _parse_mentions(args.mention),
            as_new=not args.reply,
        )
        print(f"已标成阻塞 {args.task_id} {args.sub_id}")
        return 0
    if args.task_cmd == "request":
        people = _parse_mentions([args.to])
        if not people:
            raise OpsError("请用 --to id:名字 指定同事")
        task_request(runtime, team_id, channel_id, args.task_id, args.sub_id, people[0], args.text)
        print(f"已请同事帮忙 {args.task_id} {args.sub_id}")
        return 0
    if args.task_cmd == "report":
        task_report(
            runtime,
            team_id,
            channel_id,
            args.task_id,
            args.sub_id,
            args.text,
            as_new=not args.reply,
        )
        print("已回报组长")
        return 0
    if args.task_cmd == "refuse":
        task_refuse(runtime, team_id, channel_id, args.task_id, args.sub_id, args.reason)
        print("已拒绝并告知组长")
        return 0
    if args.task_cmd == "review":
        task_review(runtime, team_id, channel_id, args.task_id, args.sub_id, args.text)
        print("已向组长提交审核")
        return 0
    if args.task_cmd == "deliver":
        task_deliver(
            runtime,
            team_id,
            channel_id,
            args.task_id,
            args.text,
            as_new=not args.reply,
        )
        print("已向人类交付")
        return 0
    if args.task_cmd == "close":
        task_close(runtime, team_id, channel_id, args.task_id)
        print(f"已关闭任务 {args.task_id}")
        return 0
    return 2


def _parse_mentions(values: list[str]) -> list[dict[str, str]]:
    people = []
    for raw in values:
        if ":" in raw:
            user_id, name = raw.split(":", 1)
        else:
            user_id, name = raw, raw
        user_id = user_id.strip()
        if not user_id:
            continue
        people.append({"id": user_id, "displayName": name.strip() or user_id, "userIdentityType": "aadUser"})
    return people


if __name__ == "__main__":
    raise SystemExit(main())
