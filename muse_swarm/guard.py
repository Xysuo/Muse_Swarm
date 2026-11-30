"""Per-thread reply limits. One short notice, then silence.

Threads are isolated by their state object. This module does not look at other
threads. Lock, ping-pong, round cap, and timeout each stop further replies.

Timeout is based on the newer of chat activity and task activity: a long-running
task that posts progress (or is updated in state) stays open even when the
channel is quiet. Pure silence with no task updates still times out.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from muse_swarm.config import GuardSettings


@dataclass(frozen=True)
class Decision:
    allow: bool
    send_notice: bool
    reason: str


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def activity_anchor(thread: dict[str, Any]) -> datetime | None:
    """Newest signal that the session is still alive (chat or task progress)."""
    candidates = [
        parse_dt(thread.get("last_task_activity")),
        parse_dt(thread.get("last_activity")),
    ]
    present = [item for item in candidates if item is not None]
    return max(present) if present else None


def evaluate(
    thread: dict[str, Any],
    peer_id: str,
    now: datetime,
    limits: GuardSettings,
    *,
    kind: str = "reply",
    count_pingpong: bool = True,
) -> Decision:
    if thread.get("locked"):
        return Decision(False, False, "locked")
    if thread.get("blocked_reason"):
        return Decision(False, False, str(thread["blocked_reason"]))

    reason = _limit_reason(
        thread,
        peer_id,
        now,
        limits,
        kind=kind,
        count_pingpong=count_pingpong,
    )
    if reason is None:
        return Decision(True, False, "ok")
    if thread.get("notice_sent"):
        return Decision(False, False, reason)
    return Decision(False, True, reason)


def _limit_reason(
    thread: dict[str, Any],
    peer_id: str,
    now: datetime,
    limits: GuardSettings,
    *,
    kind: str = "reply",
    count_pingpong: bool = True,
) -> str | None:
    timeout = int(thread.get("timeout_seconds") or limits.thread_timeout_seconds)
    last = activity_anchor(thread)
    if last is not None and (now - last).total_seconds() > timeout:
        return "timeout"
    if int(thread.get("reply_count") or 0) >= limits.max_replies_per_thread:
        return "max_replies"
    if count_pingpong and pingpong_over_limit(thread, peer_id, kind, now, limits):
        return "pingpong"
    return None


def record_reply(
    thread: dict[str, Any],
    peer_id: str,
    now: datetime,
    *,
    count_pingpong: bool = True,
    kind: str = "reply",
    count_thread: bool = True,
) -> None:
    """Count an in-thread reply, and optionally one typed ping-pong event.

    ``count_thread`` is for messages that stay in this thread. A new channel
    message can still record a typed ping-pong event without spending a reply.
    Chat-only activity does not set ``last_task_activity``.
    """
    if count_thread:
        thread["reply_count"] = int(thread.get("reply_count") or 0) + 1
    if count_pingpong:
        _remember_pingpong(thread, peer_id, kind, now)
    thread["last_activity"] = now.isoformat()


def record_task_activity(
    thread: dict[str, Any],
    now: datetime,
    *,
    reset_reply_count: bool = True,
) -> None:
    """Mark real task progress so idle timeout (and reply-round pressure) ease.

    Does not reopen a blocked or locked thread; the original requester must @
    again. Safe to call on every assign / ack / progress / report / deliver.
    """
    if thread.get("locked") or thread.get("blocked_reason"):
        return
    stamp = now.isoformat()
    thread["last_task_activity"] = stamp
    thread["last_activity"] = stamp
    if reset_reply_count:
        thread["reply_count"] = 0


def pingpong_over_limit(
    thread: dict[str, Any],
    peer_id: str,
    kind: str,
    now: datetime,
    limits: GuardSettings,
) -> bool:
    """True when this pair already sent enough of ``kind`` inside the window.

    An integer left by older state is treated as a lifetime count for every
    kind, so existing threads still stop instead of resetting mid-conversation.
    """
    cap = int(getattr(limits, "max_pingpong", 0) or 0)
    if cap <= 0:
        return False
    return _typed_count(thread, peer_id, kind, now, limits) >= cap


def channel_over_limit(stamps: list[Any], now: datetime, limits: GuardSettings) -> bool:
    cap = int(getattr(limits, "max_channel_messages", 0) or 0)
    if cap <= 0:
        return False
    return _count_stamps(stamps, now, _window(limits)) >= cap


def _window(limits: GuardSettings) -> int:
    return int(getattr(limits, "pingpong_window_seconds", 600) or 0)


def _typed_count(
    thread: dict[str, Any],
    peer_id: str,
    kind: str,
    now: datetime,
    limits: GuardSettings,
) -> int:
    raw = (thread.get("pingpong") or {}).get(peer_id)
    if isinstance(raw, int):
        return raw
    if isinstance(raw, list):
        return _count_stamps(raw, now, _window(limits))
    if isinstance(raw, dict):
        return _count_stamps(raw.get(kind) or [], now, _window(limits))
    return 0


def _count_stamps(stamps: list[Any], now: datetime, window: int) -> int:
    kept = 0
    for item in stamps:
        when = parse_dt(item if isinstance(item, str) else None)
        if when is None:
            continue
        if window > 0 and (now - when).total_seconds() > window:
            continue
        kept += 1
    return kept


def _remember_pingpong(thread: dict[str, Any], peer_id: str, kind: str, now: datetime) -> None:
    pingpong = thread.setdefault("pingpong", {})
    raw = pingpong.get(peer_id)
    if not isinstance(raw, dict):
        raw = {}
        pingpong[peer_id] = raw
    stamps = raw.get(kind)
    if not isinstance(stamps, list):
        stamps = []
    stamps.append(now.isoformat())
    raw[kind] = stamps


def record_notice(thread: dict[str, Any], reason: str) -> None:
    """Remember that the one allowed notice was sent. Do not refresh activity.

    Refreshing activity on a timeout notice would make the thread look alive
    and the next message would be answered again.
    """
    thread["notice_sent"] = True
    thread["blocked_reason"] = reason


def can_reopen(thread: dict[str, Any], sender_id: str | None, now: datetime, limits: GuardSettings) -> bool:
    if not sender_id or sender_id != thread.get("requester_id"):
        return False
    if thread.get("locked") or thread.get("blocked_reason"):
        return True
    timeout = int(thread.get("timeout_seconds") or limits.thread_timeout_seconds)
    last = activity_anchor(thread)
    if last is not None and (now - last).total_seconds() > timeout:
        return True
    return False


def reopen(thread: dict[str, Any], now: datetime) -> None:
    thread["locked"] = False
    thread["locked_at"] = None
    thread["blocked_reason"] = None
    thread["notice_sent"] = False
    thread["reply_count"] = 0
    thread["pingpong"] = {}
    stamp = now.isoformat()
    thread["last_activity"] = stamp
    thread["last_task_activity"] = stamp


def lock_thread(thread: dict[str, Any], now: datetime) -> None:
    thread["locked"] = True
    thread["locked_at"] = now.isoformat()
