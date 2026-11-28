"""Polling loop. New messages are handled once, in chronological order."""

from __future__ import annotations

import signal
import time
from datetime import datetime, timezone
from typing import Any

from muse_swarm import texts
from muse_swarm.config import Settings
from muse_swarm.graph import AuthError, ClientError, RateLimitError, ServerError, TransientError
from muse_swarm.guard import parse_dt
from muse_swarm.handler import Handler
from muse_swarm.logging_setup import get_logger, redact

logger = get_logger()


def backoff_seconds(exc: Exception, attempt: int) -> float:
    if isinstance(exc, RateLimitError):
        return max(1.0, float(exc.retry_after))
    if isinstance(exc, (ServerError, TransientError, AuthError)):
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

    def stop(self) -> None:
        self._stop = True

    def run(self, sleeper: Any = None) -> int:
        sleep = sleeper or time.sleep
        self._install_signals()
        me = self.graph.get_me()
        self.handler.self_id = str(me.get("id") or self.handler.self_id)
        display = me.get("displayName") or me.get("userPrincipalName") or self.handler.self_id
        logger.info("已登录 %s (%s)", display, self.handler.self_id)
        now = datetime.now(timezone.utc)
        self.state.ensure_ignore_before(now, self.settings.startup_skew_seconds)
        print(texts.READY_MESSAGE, flush=True)
        logger.info(texts.READY_MESSAGE)
        attempt = 0
        while not self._stop:
            try:
                self.poll_once()
                attempt = 0
                self._sleep(sleep, self.settings.poll_interval_seconds)
            except Exception as exc:
                wait = backoff_seconds(exc, attempt)
                logger.warning("轮询失败，将在 %.0f 秒后重试：%s", wait, redact(str(exc)))
                attempt += 1
                self._sleep(sleep, wait)
        logger.info("守护进程已停止")
        return 0

    def poll_once(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        handled = 0
        for channel in self.settings.channels:
            handled += self._poll_channel(channel.team_id, channel.channel_id, now)
        return handled

    def _poll_channel(self, team_id: str, channel_id: str, now: datetime) -> int:
        roots = self.graph.list_messages(team_id, channel_id, top=self.settings.message_page_size)
        scan_ids: list[str] = []
        seen: set[str] = set()
        for root in roots:
            root_id = str(root.get("id") or "")
            if not root_id or root_id in seen:
                continue
            if len(scan_ids) >= self.settings.reply_scan_limit:
                break
            scan_ids.append(root_id)
            seen.add(root_id)
        for root_id in self.state.recent_thread_ids(
            team_id, channel_id, now, self.settings.reply_lookback_hours
        ):
            if root_id not in seen:
                scan_ids.append(root_id)
                seen.add(root_id)

        messages = list(roots)
        for root_id in scan_ids:
            try:
                messages.extend(self.graph.list_replies(team_id, channel_id, root_id))
            except ClientError as exc:
                logger.warning("读取回复失败 root=%s %s", root_id, exc)
        pending = select_pending(
            messages,
            processed=self.state.processed_ids(),
            ignore_before=self.state.ignore_before(),
        )
        handled = 0
        for message in pending:
            try:
                self.handler.handle(message, team_id, channel_id, now=now)
            except ClientError as exc:
                logger.warning("消息处理失败 id=%s %s", message.get("id"), exc)
                self.state.reload()
                self.state.mark_processed(str(message.get("id") or ""), message.get("createdDateTime"))
                self.state.save()
            except (RateLimitError, ServerError, AuthError, TransientError):
                self.state.reload()
                raise
            except Exception:
                self.state.reload()
                raise
            else:
                handled += 1
        return handled

    def _install_signals(self) -> None:
        def _handle(signum: int, _frame: Any) -> None:
            logger.info("收到信号 %s，准备停止", signum)
            self._stop = True

        signal.signal(signal.SIGTERM, _handle)
        signal.signal(signal.SIGINT, _handle)

    def _sleep(self, sleeper: Any, seconds: float) -> None:
        remaining = max(0.0, seconds)
        while remaining > 0 and not self._stop:
            step = min(0.5, remaining)
            sleeper(step)
            remaining -= step
