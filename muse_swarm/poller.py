"""Polling loop. New messages are handled once, in chronological order."""

from __future__ import annotations

import os
import random
import signal
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from muse_swarm import texts
from muse_swarm.auth import LoginError, NeedsLogin
from muse_swarm.config import Settings
from muse_swarm.graph import ClientError, GraphAuthError, RateLimitError, ServerError, TransientError
from muse_swarm.guard import parse_dt
from muse_swarm.handler import Handler
from muse_swarm.inbox import sweep_timeouts
from muse_swarm.logging_setup import get_logger, redact

logger = get_logger()


def touch_daemon_heartbeat(data_dir: Path) -> None:
    """Refresh the file the Muse hook uses to see that this process is alive."""
    path = Path(data_dir) / "daemon-heartbeat"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    except OSError as exc:
        logger.warning("无法更新守护进程心跳：%s", exc)


class ChannelAccessError(Exception):
    def __init__(self, team_id: str, channel_id: str, status: int) -> None:
        self.team_id = team_id
        self.channel_id = channel_id
        self.status = status
        super().__init__(
            f"{texts.CHANNEL_READ_DENIED} team={team_id} channel={channel_id} HTTP {status}"
        )


def poll_delay(base: float, unit: float | None = None) -> float:
    spread = min(3.0, max(0.0, base) * 0.25)
    if unit is None:
        unit = random.random()
    return base + spread * unit


_RETRYABLE = (
    RateLimitError,
    ServerError,
    TransientError,
    GraphAuthError,
    ClientError,
    TimeoutError,
    ConnectionError,
    OSError,
)


def backoff_seconds(exc: Exception, attempt: int) -> float:
    if isinstance(exc, RateLimitError):
        return max(1.0, float(exc.retry_after))
    if isinstance(exc, (ServerError, TransientError, GraphAuthError)):
        return float(min(2 ** max(attempt, 0), 120))
    return float(min(2 ** max(attempt, 0), 60))


def select_pending(
    messages: list[dict[str, Any]],
    *,
    processed: set[str],
    ignore_before: datetime | None,
) -> list[dict[str, Any]]:
    chosen: list[dict[str, Any]] = []
    seen: set[str] = set()
    for message in messages:
        message_id = str(message.get("id") or "")
        if not message_id or message_id in processed or message_id in seen:
            continue
        created = parse_dt(message.get("createdDateTime"))
        if ignore_before is not None and created is not None and created < ignore_before:
            continue
        seen.add(message_id)
        chosen.append(message)
    chosen.sort(key=lambda item: (item.get("createdDateTime") or "", str(item.get("id") or "")))
    return chosen


class Poller:
    def __init__(self, settings: Settings, graph: Any, handler: Handler, state: Any) -> None:
        self.settings = settings
        self.graph = graph
        self.handler = handler
        self.state = state
        self._stop = False
        self._stop_signal = 0
        self._last_graph = 0.0

    def stop(self) -> None:
        self._stop = True

    def run(self, sleeper: Any = None) -> int:
        previous = threading.excepthook
        self._install_thread_hook()
        try:
            return self._run(sleeper)
        except Exception:
            logger.exception("守护进程异常退出")
            return 1
        finally:
            threading.excepthook = previous

    def _run(self, sleeper: Any = None) -> int:
        sleep = sleeper or time.sleep
        self._install_signals()
        try:
            me = self._load_me(sleep)
        except (NeedsLogin, LoginError) as exc:
            print(str(exc), file=sys.stderr)
            logger.error("需要重新登录：%s", exc)
            return 1
        except (TransientError, ServerError) as exc:
            print(f"无法连接 Graph：{exc}", file=sys.stderr)
            return 1
        self.handler.self_id = str(me.get("id") or self.handler.self_id)
        display = me.get("displayName") or me.get("userPrincipalName") or self.handler.self_id
        logger.info("已登录 %s (%s)", display, self.handler.self_id)
        if self.state.data.get("self_id") != self.handler.self_id or self.state.data.get("self_name") != display:
            self.state.data["self_id"] = self.handler.self_id
            self.state.data["self_name"] = display
            self.state.save()
        now = datetime.now(timezone.utc)
        lookback = int(getattr(self.settings, "replay_lookback_seconds", 0) or self.settings.startup_skew_seconds)
        self.state.ensure_ignore_before(now, lookback)
        try:
            self._probe_channels()
        except ChannelAccessError as exc:
            print(str(exc), file=sys.stderr)
            logger.error("%s", exc)
            return 1
        except (NeedsLogin, LoginError) as exc:
            print(str(exc), file=sys.stderr)
            logger.error("需要重新登录：%s", exc)
            return 1
        print(texts.READY_MESSAGE, flush=True)
        logger.info(texts.READY_MESSAGE)
        touch_daemon_heartbeat(self.settings.data_dir)
        attempt = 0
        replay = True
        while not self._stop:
            try:
                touch_daemon_heartbeat(self.settings.data_dir)
                self.poll_once(replay_seconds=lookback if replay else 0)
                replay = False
                attempt = 0
                self._sleep(sleep, poll_delay(self.settings.poll_interval_seconds))
            except ChannelAccessError as exc:
                print(str(exc), file=sys.stderr)
                logger.error("%s", exc)
                return 1
            except (NeedsLogin, LoginError) as exc:
                wait = backoff_seconds(exc, attempt)
                logger.warning(
                    "登录态暂不可用，将在 %.0f 秒后重试：%s",
                    wait,
                    redact(str(exc)),
                    exc_info=True,
                )
                attempt += 1
                self._sleep(sleep, wait)
            except _RETRYABLE as exc:
                wait = backoff_seconds(exc, attempt)
                logger.warning(
                    "轮询失败，将在 %.0f 秒后重试：%s",
                    wait,
                    redact(str(exc)),
                    exc_info=True,
                )
                attempt += 1
                self._sleep(sleep, wait)
            except Exception:
                logger.exception("守护进程异常退出")
                return 1
        if self._stop_signal:
            logger.info("守护进程因信号 %s 退出", self._stop_signal)
        else:
            logger.info("守护进程已停止")
        return 0

    def poll_once(self, now: datetime | None = None, *, replay_seconds: int = 0) -> int:
        now = now or datetime.now(timezone.utc)
        touch_daemon_heartbeat(self.settings.data_dir)
        handled = 0
        for channel in self.settings.channels:
            handled += self._poll_channel(
                channel.team_id,
                channel.channel_id,
                now,
                replay_seconds=replay_seconds,
            )
        sweep_timeouts(self.state, self.settings, now)
        return handled

    def _load_me(self, sleep: Any) -> dict[str, Any]:
        last: Exception | None = None
        for attempt in range(3):
            try:
                return self.graph.get_me()
            except (NeedsLogin, LoginError):
                raise
            except (TransientError, ServerError) as exc:
                last = exc
                if attempt >= 2:
                    raise
                sleep(min(2 ** attempt, 4))
        raise TransientError(str(last or "get_me failed"))

    def _probe_channels(self) -> None:
        for channel in self.settings.channels:
            self._pace()
            try:
                self.graph.list_messages(channel.team_id, channel.channel_id, top=1)
            except ClientError as exc:
                if exc.status in (403, 404):
                    raise ChannelAccessError(channel.team_id, channel.channel_id, exc.status) from exc
                raise

    def _poll_channel(
        self,
        team_id: str,
        channel_id: str,
        now: datetime,
        *,
        replay_seconds: int = 0,
    ) -> int:
        self._pace()
        try:
            roots = self.graph.list_messages(team_id, channel_id, top=self.settings.message_page_size)
        except ClientError as exc:
            if exc.status in (403, 404):
                raise ChannelAccessError(team_id, channel_id, exc.status) from exc
            raise
        cursor = self.state.reply_cursor(team_id, channel_id)
        baseline = self.state.ignore_before()
        if replay_seconds > 0:
            floor = now - timedelta(seconds=replay_seconds)
            if baseline is None or baseline > floor:
                baseline = floor
        messages = list(roots)
        failed = False
        covered = cursor
        scanned = self._scan_replies(
            team_id,
            channel_id,
            roots,
            messages,
            now,
            now - timedelta(seconds=replay_seconds) if replay_seconds > 0 else None,
        )
        if scanned is None:
            failed = True
        else:
            for root_id, modified in scanned:
                if modified is not None and (covered is None or modified > covered):
                    covered = modified
        pending = select_pending(
            messages,
            processed=self.state.processed_ids(),
            ignore_before=baseline,
        )
        handled = 0
        handle_failed = False
        for message in pending:
            try:
                self.handler.handle(message, team_id, channel_id, now=now)
            except ClientError as exc:
                logger.warning("消息处理失败 id=%s %s", message.get("id"), exc, exc_info=True)
                handle_failed = True
            else:
                handled += 1
        if not failed and not handle_failed:
            dirty = False
            if covered is not None:
                before = self.state.reply_cursor(team_id, channel_id)
                self.state.set_reply_cursor(team_id, channel_id, covered)
                dirty = self.state.reply_cursor(team_id, channel_id) != before
            scanned_ids = [root_id for root_id, _modified in (scanned or [])]
            if self._mark_scans(team_id, channel_id, messages, now, scanned_ids):
                dirty = True
            if dirty:
                self.state.save()
        return handled

    def _scan_replies(
        self,
        team_id: str,
        channel_id: str,
        roots: list[dict[str, Any]],
        messages: list[dict[str, Any]],
        now: datetime,
        replay_floor: datetime | None,
    ) -> list[tuple[str, datetime | None]] | None:
        """Pull replies for roots inside the lookback window.

        A reply does not change the root's lastModifiedDateTime, and a root
        that never @ mentioned this Muse has no local thread. The window is
        what makes those replies visible. Graph channel messages/delta is not
        used: v1.0 does not document it, and the beta command that accepts
        delegated ChannelMessage.Read.All still says replies must be listed
        separately and the first sync downloads the whole history.

        Returns the roots whose replies were fetched, or None when a fetch failed.
        """
        window = timedelta(hours=int(self.settings.reply_lookback_hours or 24))
        cutoff = now - window
        if replay_floor is not None and replay_floor < cutoff:
            cutoff = replay_floor
        self.state.prune_watched_roots(team_id, channel_id, cutoff)
        for root_id in self.state.recent_thread_ids(
            team_id,
            channel_id,
            now,
            self.settings.reply_lookback_hours,
            limit=self.settings.recent_thread_limit,
        ):
            self.state.note_watched_root(team_id, channel_id, root_id, now)
        for root in roots:
            root_id = str(root.get("id") or "")
            created = parse_dt(root.get("createdDateTime"))
            if not root_id:
                continue
            if created is not None and created < cutoff:
                logger.debug("跳过过旧根消息 id=%s created=%s", root_id, root.get("createdDateTime"))
                continue
            self.state.note_watched_root(team_id, channel_id, root_id, created or now)
        fetched: list[tuple[str, datetime | None]] = []
        limit = int(self.settings.reply_scan_limit or 0)
        for root_id in self.state.watched_scan_order(team_id, channel_id):
            if limit > 0 and len(fetched) >= limit:
                logger.debug("本轮回复扫描已达 reply_scan_limit=%s，其余线程下轮再看", limit)
                break
            self._pace()
            try:
                replies = self.graph.list_replies(team_id, channel_id, root_id)
            except ClientError as exc:
                logger.warning("读取回复失败 root=%s %s", root_id, exc, exc_info=True)
                return None
            logger.debug("跟踪线程 root=%s 拉取回复 %s 条（不看根消息 lastModifiedDateTime）", root_id, len(replies))
            messages.extend(replies)
            fetched.append((root_id, _root_modified(roots, root_id)))
        return fetched

    def _mark_scans(
        self,
        team_id: str,
        channel_id: str,
        messages: list[dict[str, Any]],
        now: datetime,
        scanned_ids: list[str],
    ) -> bool:
        watched = (self.state.channel(team_id, channel_id).get("watched_roots") or {})
        if not isinstance(watched, dict) or not watched:
            return False
        newest: dict[str, tuple[datetime, str]] = {}
        for item in messages:
            root_id = str(item.get("replyToId") or "")
            if not root_id or root_id not in watched:
                continue
            if not self.state.is_processed(str(item.get("id") or "")):
                continue
            created = parse_dt(item.get("createdDateTime"))
            if created is None:
                continue
            current = newest.get(root_id)
            if current is None or created >= current[0]:
                newest[root_id] = (created, str(item.get("id") or ""))
        changed = False
        for root_id in scanned_ids:
            item = watched.get(root_id)
            if not isinstance(item, dict):
                continue
            reply_until, reply_id = newest.get(root_id, (None, ""))
            before = (item.get("last_scan"), item.get("reply_until"), item.get("last_reply_id"))
            self.state.mark_watched_scan(team_id, channel_id, root_id, now, reply_until, reply_id)
            after = (item.get("last_scan"), item.get("reply_until"), item.get("last_reply_id"))
            if after != before:
                changed = True
        return changed

    def _pace(self) -> None:
        gap = float(self.settings.min_request_interval_seconds or 0)
        if gap <= 0:
            return
        now = time.monotonic()
        wait = gap - (now - self._last_graph)
        if wait > 0:
            time.sleep(wait)
        self._last_graph = time.monotonic()

    def _install_signals(self) -> None:
        def _handle(signum: int, _frame: Any) -> None:
            logger.info("收到信号 %s，准备停止", signum)
            self._stop = True
            self._stop_signal = signum

        signal.signal(signal.SIGTERM, _handle)
        signal.signal(signal.SIGINT, _handle)

    def _install_thread_hook(self) -> None:
        def _hook(args: threading.ExceptHookArgs) -> None:
            if args.exc_type is SystemExit:
                return
            logger.error(
                "线程异常，守护进程退出",
                exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
            )
            os._exit(1)

        threading.excepthook = _hook

    def _sleep(self, sleeper: Any, seconds: float) -> None:
        remaining = max(0.0, seconds)
        ticks = 0
        while remaining > 0 and not self._stop:
            if ticks % 60 == 0:
                touch_daemon_heartbeat(self.settings.data_dir)
            step = min(0.5, remaining)
            sleeper(step)
            remaining -= step
            ticks += 1


def _root_time(root: dict[str, Any]) -> datetime | None:
    return parse_dt(root.get("lastModifiedDateTime") or root.get("createdDateTime"))


def _root_modified(roots: list[dict[str, Any]], root_id: str) -> datetime | None:
    for root in roots:
        if str(root.get("id") or "") == root_id:
            return _root_time(root)
    return None
