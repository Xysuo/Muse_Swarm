"""Command line: check, login, teams, run."""

from __future__ import annotations

import argparse
import sys

from muse_swarm.auth import Authenticator, LoginError, NeedsLogin
from muse_swarm.config import load_settings
from muse_swarm.graph import GraphClient
from muse_swarm.handler import Handler
from muse_swarm.instance import InstanceLock
from muse_swarm.logging_setup import configure_logging, get_logger
from muse_swarm.poller import Poller
from muse_swarm.secure import prepare_runtime_dirs
from muse_swarm.selfcheck import run_checks
from muse_swarm.state import StateStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="muse-swarm", description="单台 Muse VM 的 Teams 频道协同底座")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="检查 Python、依赖、目录和网络")
    sub.add_parser("login", help="设备码登录并调用 Graph /me 验活")
    sub.add_parser("teams", help="列出已加入的团队和频道编号")
    sub.add_parser("run", help="启动轮询守护进程")
    args = parser.parse_args(argv)

    if args.command == "check":
        result = run_checks()
        for line in result.lines:
            print(line)
        return 1 if result.failures else 0
    try:
        if args.command == "login":
            return login()
        if args.command == "teams":
            return list_teams()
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
    handler = Handler(
        graph=graph,
        state=state,
        self_id="",
        guard=settings.guard,
        owners=set(settings.owners),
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


if __name__ == "__main__":
    raise SystemExit(main())
