"""Human-style collaboration: typed guards, ack/progress, and peer requests."""

from __future__ import annotations

from datetime import timedelta

import pytest

from muse_swarm.guard import evaluate, record_reply
from muse_swarm.inbox import Inbox, inbox_dir_for, sweep_timeouts
from muse_swarm.ops import (
    OpsError,
    send,
    task_ack,
    task_assign,
    task_blocked,
    task_close,
    task_deliver,
    task_progress,
    task_report,
    task_request,
    task_split,
)
from muse_swarm.config import GuardSettings
from tests.fakes import message
from tests.test_guard import LIMITS, NOW, fresh
from tests.test_swarm import CHANNEL, HUMAN, TEAM, Muse


def _pair(tmp_path):
    graph_box = {}
    from tests.fakes import FakeGraph

    graph = FakeGraph()
    graph_box["graph"] = graph
    leader = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    dev = Muse(tmp_path / "dev", graph, "muse-dev", "开发")
    peer = Muse(tmp_path / "peer", graph, "muse-peer", "同事")
    for muse, role in ((leader, "leader"), (dev, "developer"), (peer, "tester")):
        muse.state.set_role(TEAM, CHANNEL, role, now=NOW)
        muse.state.upsert_roster(TEAM, CHANNEL, "muse-leader", "组长", "leader")
        muse.state.upsert_roster(TEAM, CHANNEL, "muse-dev", "开发", "developer")
        muse.state.upsert_roster(TEAM, CHANNEL, "muse-peer", "同事", "tester")
        muse.state.save()
    thread = leader.state.thread(TEAM, CHANNEL, "root-1", NOW)
    thread["requester_id"] = HUMAN
    thread["requester_name"] = "Alice"
    leader.state.save()
    task_split(
        leader.rt,
        TEAM,
        CHANNEL,
        "root-1",
        [{"title": "做接口", "role": "developer", "depends_on": []}],
    )
    task_assign(leader.rt, TEAM, CHANNEL, "root-1", "s1", "muse-dev")
    return graph, leader, dev, peer


def _incoming(sender, item, message_id, *, reply_to):
    return message(
        message_id,
        sender.self_id,
        sender.name,
        item["html"],
        item["mentions"],
        reply_to=reply_to,
    )


def test_assignment_hint_and_ack_stays_in_thread(tmp_path):
    graph, leader, dev, _peer = _pair(tmp_path)
    posted = graph.sent[-1]
    result = dev.handler.handle(
        _incoming(leader, posted, "assign-1", reply_to="root-1"),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    assert result == "queued_assignment"
    events = Inbox(inbox_dir_for(dev.state.path)).list_events()
    assert events[-1]["kind"] == "assignment"
    assert "task ack" in events[-1]["text"]
    mirrored = dev.state.get_task(TEAM, CHANNEL, "root-1")
    assert mirrored["subtasks"][0]["assigned_at"]

    before_posts = len(graph.posts)
    dev.state.thread(TEAM, CHANNEL, "root-1", NOW)["reply_count"] = 12
    dev.state.save()
    with pytest.raises(OpsError, match="回复上限"):
        task_ack(dev.rt, TEAM, CHANNEL, "root-1", "s1", "我来做。")
    assert len(graph.posts) == before_posts
    dev.state.thread(TEAM, CHANNEL, "root-1", NOW)["reply_count"] = 0
    dev.state.save()
    task_ack(dev.rt, TEAM, CHANNEL, "root-1", "s1", "我来做，今天能交。")
    assert len(graph.posts) == before_posts
    assert graph.sent[-1]["root_id"] == "root-1"
    assert graph.sent[-1]["mentions"] == []
    sub = dev.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]
    assert sub["status"] == "acked"
    assert sub["acked_at"]


def test_leader_reads_unmentioned_ack_and_new_report(tmp_path):
    graph, leader, dev, peer = _pair(tmp_path)
    dev.handler.handle(
        _incoming(leader, graph.sent[-1], "assign-1", reply_to="root-1"),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    task_ack(dev.rt, TEAM, CHANNEL, "root-1", "s1", "我接了。")
    ack = graph.sent[-1]
    heard = leader.handler.handle(
        _incoming(dev, ack, "ack-1", reply_to="root-1"),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    assert heard == "recorded_ack"
    assert leader.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]["status"] == "acked"

    task_progress(dev.rt, TEAM, CHANNEL, "root-1", "s1", "接口通了。")
    leader.handler.handle(
        _incoming(dev, graph.sent[-1], "progress-1", reply_to="root-1"),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    progressed = leader.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]
    assert progressed["status"] == "in_progress"
    assert "接口通了" in progressed["last_progress"]

    replies_before = dev.state.thread(TEAM, CHANNEL, "root-1", NOW)["reply_count"]
    task_blocked(
        dev.rt,
        TEAM,
        CHANNEL,
        "root-1",
        "s1",
        "测试环境没有账号",
        "只读账号",
        as_new=True,
    )
    assert dev.state.thread(TEAM, CHANNEL, "root-1", NOW)["reply_count"] == replies_before
    assert "来源线程 root-1" in graph.posts[-1]["html"]
    leader.handler.handle(
        _incoming(dev, graph.posts[-1], "blocked-1", reply_to=None),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    blocked = leader.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]
    assert blocked["status"] == "blocked"
    assert blocked["blocked_reason"] == "测试环境没有账号"
    assert blocked["blocked_need"] == "只读账号"

    task_request(
        dev.rt,
        TEAM,
        CHANNEL,
        "root-1",
        "s1",
        {"id": "muse-peer", "displayName": "同事"},
        "账号你那边有吗？",
    )
    assert dev.state.thread(TEAM, CHANNEL, "root-1", NOW)["reply_count"] == replies_before
    asked = peer.handler.handle(
        _incoming(dev, graph.posts[-1], "request-1", reply_to=None),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    assert asked == "queued_peer_request"
    kinds = [item["kind"] for item in Inbox(inbox_dir_for(peer.state.path)).list_events()]
    assert "peer_request" in kinds

    task_report(dev.rt, TEAM, CHANNEL, "root-1", "s1", "接口好了。", as_new=True)
    assert dev.state.thread(TEAM, CHANNEL, "root-1", NOW)["reply_count"] == replies_before
    leader.handler.handle(
        _incoming(dev, graph.posts[-1], "report-1", reply_to=None),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    assert leader.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]["status"] == "done"


def test_plain_send_does_not_spend_report_quota(tmp_path):
    graph, leader, _dev, _peer = _pair(tmp_path)
    send(leader.rt, TEAM, CHANNEL, "先看一眼。", [], "reply", root_id="root-1")
    thread = leader.state.thread(TEAM, CHANNEL, "root-1", NOW)
    assert thread["reply_count"] >= 1
    assert thread.get("pingpong") in ({}, None) or "reply" not in (thread.get("pingpong") or {})

    limits = GuardSettings(max_replies_per_thread=20, max_pingpong=2, pingpong_window_seconds=600)
    counted = fresh()
    record_reply(counted, "peer", NOW, kind="ack")
    record_reply(counted, "peer", NOW, kind="ack")
    blocked = evaluate(counted, "peer", NOW, limits, kind="ack")
    assert blocked.allow is False and blocked.reason == "pingpong"
    assert evaluate(counted, "peer", NOW, limits, kind="report").allow is True

    stale = fresh()
    stale["pingpong"] = {"peer": {"report": [(NOW - timedelta(seconds=601)).isoformat()]}}
    record_reply(stale, "peer", NOW, kind="report")
    assert evaluate(stale, "peer", NOW, limits, kind="report").allow is True
    record_reply(stale, "peer", NOW, kind="report")
    assert evaluate(stale, "peer", NOW, limits, kind="report").reason == "pingpong"

    leader.settings.guard.max_channel_messages = 1
    with pytest.raises(OpsError, match="频道里消息太密"):
        send(leader.rt, TEAM, CHANNEL, "再发一条。", [], "new", source="root-1")


def test_deliver_new_posts_and_leaves_a_short_note(tmp_path):
    graph, leader, dev, _peer = _pair(tmp_path)
    dev.handler.handle(
        _incoming(leader, graph.sent[-1], "assign-1", reply_to="root-1"),
        TEAM,
        CHANNEL,
        now=NOW,
    )
    task_report(dev.rt, TEAM, CHANNEL, "root-1", "s1", "做完了。")
    leader.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]["status"] = "done"
    leader.state.save()
    task_deliver(leader.rt, TEAM, CHANNEL, "root-1", "接口已经可用。", as_new=True)
    assert leader.state.get_task(TEAM, CHANNEL, "root-1")["delivered"] is True
    assert any(HUMAN in str(item.get("mentions")) for item in graph.posts)
    assert "来源线程 root-1" in graph.posts[-1]["html"]
    assert "结果已另发一条频道消息" in graph.sent[-1]["html"]
    assert graph.sent[-1]["mentions"] == []

    full = leader.state.thread(TEAM, CHANNEL, "root-1", NOW)
    full["reply_count"] = leader.settings.guard.max_replies_per_thread
    leader.state.get_task(TEAM, CHANNEL, "root-1")["delivered"] = False
    leader.state.save()
    posts = len(graph.posts)
    task_deliver(leader.rt, TEAM, CHANNEL, "root-1", "补充一句。", as_new=True)
    assert len(graph.posts) == posts + 1
    assert leader.state.get_task(TEAM, CHANNEL, "root-1")["delivered"] is True

    task_close(leader.rt, TEAM, CHANNEL, "root-1")
    with pytest.raises(OpsError):
        task_deliver(leader.rt, TEAM, CHANNEL, "root-1", "关掉了还发。", as_new=True)


def test_ack_timeout_is_separate_from_the_long_timeout(tmp_path):
    _graph, leader, _dev, _peer = _pair(tmp_path)
    sub = leader.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]
    sub["assigned_at"] = (NOW - timedelta(seconds=400)).isoformat()
    leader.state.save()
    assert sweep_timeouts(leader.state, leader.settings, NOW) == 1
    events = Inbox(inbox_dir_for(leader.state.path)).list_events()
    assert [item["kind"] for item in events] == ["ack_timeout"]
    assert sweep_timeouts(leader.state, leader.settings, NOW) == 0

    overdue = leader.state.get_task(TEAM, CHANNEL, "root-1")["subtasks"][0]
    overdue["assigned_at"] = (NOW - timedelta(seconds=2000)).isoformat()
    overdue["ack_timeout_notified"] = False
    overdue["timeout_notified"] = False
    leader.state.save()
    assert sweep_timeouts(leader.state, leader.settings, NOW) == 1
    kinds = [item["kind"] for item in Inbox(inbox_dir_for(leader.state.path)).list_events()]
    assert kinds.count("timeout") == 1
    assert kinds.count("ack_timeout") == 1


def test_typed_guard_still_stops_a_real_burst():
    thread = fresh()
    record_reply(thread, "alice", NOW)
    record_reply(thread, "alice", NOW)
    decision = evaluate(thread, "alice", NOW, LIMITS)
    assert decision.allow is False
    assert decision.reason == "max_replies"
