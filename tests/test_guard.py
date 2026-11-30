from datetime import datetime, timedelta, timezone

from muse_swarm.config import GuardSettings
from muse_swarm.guard import (
    can_reopen,
    evaluate,
    lock_thread,
    record_notice,
    record_reply,
    record_task_activity,
    reopen,
)

LIMITS = GuardSettings(max_replies_per_thread=2, max_pingpong=2, thread_timeout_seconds=100)
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def fresh() -> dict:
    return {
        "reply_count": 0,
        "pingpong": {},
        "locked": False,
        "blocked_reason": None,
        "notice_sent": False,
        "requester_id": "human",
        "last_activity": NOW.isoformat(),
        "last_task_activity": NOW.isoformat(),
        "timeout_seconds": 100,
    }


def test_allows_until_round_cap_then_one_notice():
    thread = fresh()
    assert evaluate(thread, "human", NOW, LIMITS).allow is True
    record_reply(thread, "human", NOW)
    record_reply(thread, "human", NOW)
    first = evaluate(thread, "other", NOW, LIMITS)
    assert first.allow is False
    assert first.send_notice is True
    assert first.reason == "max_replies"
    record_notice(thread, first.reason)
    second = evaluate(thread, "other", NOW, LIMITS)
    assert second.allow is False
    assert second.send_notice is False


def test_pingpong_is_per_peer():
    limits = GuardSettings(max_replies_per_thread=10, max_pingpong=2, thread_timeout_seconds=100)
    thread = fresh()
    record_reply(thread, "alice", NOW)
    record_reply(thread, "alice", NOW)
    blocked = evaluate(thread, "alice", NOW, limits)
    assert blocked.reason == "pingpong"
    assert blocked.send_notice is True
    other = evaluate(thread, "bob", NOW, limits)
    assert other.allow is True


def test_timeout_notice_does_not_refresh_activity():
    thread = fresh()
    old = NOW - timedelta(seconds=101)
    thread["last_activity"] = old.isoformat()
    thread["last_task_activity"] = old.isoformat()
    decision = evaluate(thread, "stranger", NOW, LIMITS)
    assert decision.reason == "timeout"
    assert decision.send_notice is True
    record_notice(thread, decision.reason)
    assert thread["last_activity"] == old.isoformat()
    again = evaluate(thread, "stranger", NOW + timedelta(seconds=5), LIMITS)
    assert again.send_notice is False
    assert again.allow is False


def test_task_activity_prevents_timeout_when_chat_is_idle():
    thread = fresh()
    old = NOW - timedelta(seconds=101)
    thread["last_activity"] = old.isoformat()
    # Task still moving: progress written after the chat went quiet.
    record_task_activity(thread, NOW - timedelta(seconds=10))
    decision = evaluate(thread, "stranger", NOW, LIMITS)
    assert decision.allow is True
    assert decision.reason == "ok"


def test_task_activity_resets_reply_count_but_not_blocked_thread():
    thread = fresh()
    record_reply(thread, "human", NOW)
    record_reply(thread, "human", NOW)
    assert evaluate(thread, "other", NOW, LIMITS).reason == "max_replies"
    record_task_activity(thread, NOW)
    assert thread["reply_count"] == 0
    assert evaluate(thread, "other", NOW, LIMITS).allow is True

    blocked = fresh()
    blocked["blocked_reason"] = "timeout"
    blocked["notice_sent"] = True
    old = blocked["last_activity"]
    record_task_activity(blocked, NOW + timedelta(hours=1))
    assert blocked["blocked_reason"] == "timeout"
    assert blocked["last_activity"] == old


def test_lock_is_silent_until_requester_reopens():
    thread = fresh()
    lock_thread(thread, NOW)
    decision = evaluate(thread, "human", NOW, LIMITS)
    assert decision.reason == "locked"
    assert decision.send_notice is False
    assert can_reopen(thread, "human", NOW, LIMITS) is True
    assert can_reopen(thread, "other", NOW, LIMITS) is False
    reopen(thread, NOW)
    assert thread["locked"] is False
    assert evaluate(thread, "human", NOW, LIMITS).allow is True


def test_separate_thread_objects_do_not_share_counters():
    first = fresh()
    second = fresh()
    record_reply(first, "human", NOW)
    record_reply(first, "human", NOW)
    assert evaluate(first, "human", NOW, LIMITS).allow is False
    assert evaluate(second, "human", NOW, LIMITS).allow is True
