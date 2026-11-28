"""Per-thread reply limits. One short notice, then silence.

Threads are isolated by their state object. This module does not look at other
threads. Lock, ping-pong, round cap, and timeout each stop further replies.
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


def evaluate(thread: dict[str, Any], peer_id: str, now: datetime, limits: GuardSettings) -> Decision:
    if thread.get("locked"):
        return Decision(False, False, "locked")
    if thread.get("blocked_reason"):
        return Decision(False, False, str(thread["blocked_reason"]))

    reason = _limit_reason(thread, peer_id, now, limits)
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
) -> str | None:
    timeout = int(thread.get("timeout_seconds") or limits.thread_timeout_seconds)
    last = parse_dt(thread.get("last_activity"))
    if last is not None and (now - last).total_seconds() > timeout:
        return "timeout"
    if int(thread.get("reply_count") or 0) >= limits.max_replies_per_thread:
        return "max_replies"
    pair = int((thread.get("pingpong") or {}).get(peer_id) or 0)
    if pair >= limits.max_pingpong:
        return "pingpong"
    return None


def record_reply(thread: dict[str, Any], peer_id: str, now: datetime) -> None:
    thread["reply_count"] = int(thread.get("reply_count") or 0) + 1
    pingpong = thread.setdefault("pingpong", {})
    pingpong[peer_id] = int(pingpong.get(peer_id) or 0) + 1
    thread["last_activity"] = now.isoformat()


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
    last = parse_dt(thread.get("last_activity"))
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
    thread["last_activity"] = now.isoformat()


def lock_thread(thread: dict[str, Any], now: datetime) -> None:
    thread["locked"] = True
    thread["locked_at"] = now.isoformat()
