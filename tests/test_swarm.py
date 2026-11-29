"""Multi-Muse coordination through the daemon's CLI operations and a fake Graph."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from muse_swarm.config import ChannelRef, GuardSettings, Settings
from muse_swarm.handler import Handler
from muse_swarm.inbox import Inbox, inbox_dir_for, sweep_timeouts
from muse_swarm.mentions import build_mention_message
from muse_swarm.ops import (
    OpsError,
    Runtime,
    role_assign,
    send,
    task_assign,
    task_close,
    task_deliver,
    task_refuse,
    task_report,
    task_review,
    task_split,
)
from muse_swarm.protocol import protocol_footer
from muse_swarm.roster import parse_role_claim
from muse_swarm.state import StateStore
from tests.fakes import FakeGraph, mention, message

TEAM = "team-1"
CHANNEL = "channel-1"
HUMAN = "human-1"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def test_role_claim_parser_keeps_member_announcements():
    member = parse_role_claim("我已认领本频道组员身份。听候安排。")
    assert member is not None and member.role == "member" and member.kind == "self"
    leader = parse_role_claim("我已认领本频道组长。请以下成员担任组员：")
    assert leader is not None and leader.role == "leader" and leader.kind == "self"
    order = parse_role_claim("@Muse 认领 developer，专长：实现接口")
    assert order is not None and order.role == "developer" and order.kind == "order"
    assert order.specialty == "实现接口"
    custom = parse_role_claim("认领 写文档")
    assert custom is not None and custom.role == "写文档" and custom.kind == "order"
    assert parse_role_claim("在本频道担任组长") is None


class Muse:
    def __init__(self, root, graph: FakeGraph, self_id: str, name: str) -> None:
        root.mkdir(parents=True, exist_ok=True)
        self.self_id = self_id
        self.name = name
        self.settings = Settings(
            client_id="client",
            tenant_id="tenant",
            channels=[ChannelRef(TEAM, CHANNEL)],
            data_dir=root,
            guard=GuardSettings(),
        )
        self.state = StateStore(root / "state.json")
        self.state.data["self_id"] = self_id
        self.state.data["self_name"] = name
        self.handler = Handler(graph=graph, state=self.state, self_id=self_id, guard=self.settings.guard)
        self.rt = Runtime(self.settings, self.state, graph, self_id, now=NOW)


def _mention_ids(item: dict) -> list[str]:
    found = []
    for entry in item.get("mentions") or []:
        user = (entry.get("mentioned") or {}).get("user") or {}
        if user.get("id"):
            found.append(user["id"])
    return found


def _publish(graph: FakeGraph, sender: Muse, others: list[Muse], start: int) -> None:
    for offset, item in enumerate(graph.sent[start:]):
        incoming = message(
            f"{sender.self_id}-said-{start}-{offset}",
            sender.self_id,
            sender.name,
            item["html"],
            item["mentions"],
            reply_to=item["root_id"],
        )
        for other in others:
            if other.self_id == sender.self_id:
                continue
            other.handler.handle(incoming, item["team_id"], item["channel_id"], now=NOW)


def _relay(graph: FakeGraph, sender: Muse, recipient: Muse, label: str) -> str:
    item = graph.sent[-1]
    incoming = message(
        label,
        sender.self_id,
        sender.name,
        item["html"],
        item["mentions"],
        reply_to=item["root_id"],
    )
    return recipient.handler.handle(incoming, item["team_id"], item["channel_id"], now=NOW)


def _claim(graph: FakeGraph, muse: Muse, role: str, specialty: str, others: list[Muse]) -> None:
    start = len(graph.sent)
    text = f'<p><at id="0">{muse.name}</at> 认领 {role}，专长：{specialty}</p>'
    incoming = message(
        f"order-{role}",
        HUMAN,
        "Alice",
        text,
        [mention(muse.self_id, muse.name)],
    )
    for other in others:
        if other.self_id == muse.self_id:
            continue
        other.handler.handle(incoming, TEAM, CHANNEL, now=NOW)
    result = muse.handler.handle(incoming, TEAM, CHANNEL, now=NOW)
    assert result.startswith("claimed_")
    _publish(graph, muse, others, start)


def test_four_muses_finish_one_task_and_reject_wrong_role(tmp_path):
    graph = FakeGraph()
    leader = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    developer = Muse(tmp_path / "developer", graph, "muse-dev", "开发")
    tester = Muse(tmp_path / "tester", graph, "muse-test", "测试")
    reviewer = Muse(tmp_path / "reviewer", graph, "muse-rev", "审核")
    muses = [leader, developer, tester, reviewer]

    _claim(graph, leader, "leader", "拆任务", muses)
    _claim(graph, developer, "developer", "实现接口", muses)
    _claim(graph, tester, "tester", "回归", muses)
    _claim(graph, reviewer, "reviewer", "看差异", muses)
    roles = {person["role"] for person in leader.state.roster_of(TEAM, CHANNEL)}
    assert roles == {"leader", "developer", "tester", "reviewer"}

    order = message(
        "order-1",
        HUMAN,
        "Alice",
        f'<p><at id="0">{leader.name}</at> 请处理登录页</p>',
        [mention(leader.self_id, leader.name)],
    )
    assert leader.handler.handle(order, TEAM, CHANNEL, now=NOW) == "ignored_no_intent"
    task_split(
        leader.rt,
        TEAM,
        CHANNEL,
        "order-1",
        [
            {"title": "实现", "role": "developer", "depends_on": []},
            {"title": "测试", "role": "tester", "depends_on": ["实现"]},
            {"title": "审核", "role": "reviewer", "depends_on": ["测试"]},
        ],
    )
    sent_before = len(graph.sent)
    with pytest.raises(OpsError, match="上游"):
        task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s2", tester.self_id)
    with pytest.raises(OpsError, match="只能派给"):
        task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", tester.self_id)
    assert len(graph.sent) == sent_before

    forged_html, forged_mentions = build_mention_message(
        "实现\n" + protocol_footer(kind="assign", task="order-1", sub="s1", role="developer", leader=leader.self_id),
        [{"id": tester.self_id, "displayName": tester.name}],
    )
    forged = message(
        "forged-role",
        leader.self_id,
        leader.name,
        forged_html,
        forged_mentions,
        reply_to="order-1",
    )
    assert tester.handler.handle(forged, TEAM, CHANNEL, now=NOW) == "rejected_wrong_role"
    assert tester.state.get_task(TEAM, CHANNEL, "order-1") is None

    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", developer.self_id)
    assert _relay(graph, leader, developer, "assign-dev") == "queued_assignment"
    task_report(developer.rt, TEAM, CHANNEL, "order-1", "s1", "实现完成")
    assert HUMAN not in _mention_ids(graph.sent[-1])
    assert _mention_ids(graph.sent[-1]) == [leader.self_id]
    assert _relay(graph, developer, leader, "report-dev") == "recorded_report"

    assert task_review(reviewer.rt, TEAM, CHANNEL, "order-1", "s1", "接口缺错误码") is None
    assert _mention_ids(graph.sent[-1]) == [leader.self_id]
    assert _relay(graph, reviewer, leader, "review-1") == "recorded_review"
    reviews = leader.state.get_task(TEAM, CHANNEL, "order-1")["subtasks"][0]["reviews"]
    assert reviews[0]["from"] == reviewer.self_id

    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s2", tester.self_id)
    assert _relay(graph, leader, tester, "assign-test") == "queued_assignment"
    task_report(tester.rt, TEAM, CHANNEL, "order-1", "s2", "测试通过")
    assert _relay(graph, tester, leader, "report-test") == "recorded_report"

    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s3", "auto")
    assert _mention_ids(graph.sent[-1]) == [reviewer.self_id]
    assert _relay(graph, leader, reviewer, "assign-rev") == "queued_assignment"
    task_report(reviewer.rt, TEAM, CHANNEL, "order-1", "s3", "可以交付")
    assert _relay(graph, reviewer, leader, "report-rev") == "recorded_report"

    send(
        developer.rt,
        TEAM,
        CHANNEL,
        "测试接口用 JSON",
        [{"id": tester.self_id, "displayName": tester.name}],
        "reply",
        root_id="order-1",
    )
    assert _mention_ids(graph.sent[-1]) == [tester.self_id]
    with pytest.raises(OpsError, match="task deliver"):
        send(
            leader.rt,
            TEAM,
            CHANNEL,
            "绕过交付直接告诉人类",
            [{"id": HUMAN, "displayName": "Alice"}],
            "reply",
            root_id="order-1",
        )

    task_deliver(leader.rt, TEAM, CHANNEL, "order-1", "登录页已完成")
    human_messages = [item for item in graph.sent + graph.posts if HUMAN in _mention_ids(item)]
    assert len(human_messages) == 1
    assert "登录页已完成" in human_messages[0]["html"]
    assert _mention_ids(human_messages[0]) == [HUMAN]

    task_close(leader.rt, TEAM, CHANNEL, "order-1")
    with pytest.raises(OpsError, match="关闭"):
        task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", developer.self_id)
    with pytest.raises(OpsError, match="关闭"):
        send(
            leader.rt,
            TEAM,
            CHANNEL,
            "再补一句",
            [{"id": developer.self_id, "displayName": developer.name}],
            "reply",
            root_id="order-1",
        )
    again = message(
        "order-again",
        HUMAN,
        "Alice",
        f'<p><at id="0">{leader.name}</at> 请再处理</p>',
        [mention(leader.self_id, leader.name)],
        reply_to="order-1",
    )
    leader.handler.handle(again, TEAM, CHANNEL, now=NOW)
    assert leader.state.thread(TEAM, CHANNEL, "order-1", NOW)["locked"] is True


def test_two_teams_three_channels_stay_isolated(tmp_path):
    graph = FakeGraph()
    primary = Muse(tmp_path / "primary", graph, "muse-a", "甲")
    other = Muse(tmp_path / "other", graph, "muse-b", "乙")
    primary.state.set_role("t1", "c1", "leader", now=NOW)
    primary.state.set_role("t1", "c2", "developer", now=NOW)
    primary.state.set_role("t2", "c1", "leader", now=NOW)
    with pytest.raises(OpsError, match="只有组长"):
        task_split(
            primary.rt,
            "t1",
            "c2",
            "job",
            [{"title": "实现", "role": "developer", "depends_on": []}],
        )
    task_split(
        primary.rt,
        "t1",
        "c1",
        "job-a",
        [{"title": "实现", "role": "developer", "depends_on": []}],
    )
    assert primary.state.get_task("t2", "c1", "job-a") is None
    assert other.state.get_task("t1", "c1", "job-a") is None
    for team, channel, mid in (("t1", "c1", "m-a"), ("t1", "c2", "m-b"), ("t2", "c1", "m-c")):
        primary.handler.handle(
            message(mid, HUMAN, "Alice", "<p><at id=\"0\">甲</at> 请处理</p>", [mention(primary.self_id, "甲")]),
            team,
            channel,
            now=NOW,
        )
    inbox = Inbox(inbox_dir_for(primary.state.path))
    assert len(inbox.list_events(team_id="t1", channel_id="c1")) == 1
    assert len(inbox.list_events(team_id="t1", channel_id="c2")) == 1
    assert len(inbox.list_events(team_id="t2", channel_id="c1")) == 1
    assert Inbox(inbox_dir_for(other.state.path)).list_events() == []
    assert graph.sent == []


def test_timeout_event_is_written_once_across_restart(tmp_path):
    graph = FakeGraph()
    leader = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    leader.state.set_role(TEAM, CHANNEL, "leader", now=NOW)
    leader.state.upsert_roster(TEAM, CHANNEL, "muse-dev", "开发", "developer")
    leader.state.save()
    task_split(leader.rt, TEAM, CHANNEL, "order-1", [{"title": "实现", "role": "developer", "depends_on": []}])
    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", "muse-dev")
    task = leader.state.get_task(TEAM, CHANNEL, "order-1")
    task["subtasks"][0]["assigned_at"] = (NOW - timedelta(seconds=2000)).isoformat()
    leader.state.put_task(TEAM, CHANNEL, task)
    leader.state.save()
    assert sweep_timeouts(leader.state, leader.settings, NOW) == 1
    assert sweep_timeouts(leader.state, leader.settings, NOW) == 0
    reloaded = StateStore(leader.state.path)
    assert sweep_timeouts(reloaded, leader.settings, NOW) == 0
    events = Inbox(leader.settings.inbox_dir).list_events()
    assert len(events) == 1
    assert events[0]["kind"] == "timeout"
    assert graph.sent == [] or "超时" not in graph.sent[-1]["html"]


def test_pingpong_sends_one_notice(tmp_path):
    graph = FakeGraph()
    muse = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    thread = muse.state.thread(TEAM, CHANNEL, "root", NOW)
    thread["pingpong"]["peer-1"] = 4
    thread["last_activity"] = NOW.isoformat()
    with pytest.raises(OpsError):
        send(
            muse.rt,
            TEAM,
            CHANNEL,
            "再问一次",
            [{"id": "peer-1", "displayName": "同伴"}],
            "reply",
            root_id="root",
        )
    notices = [item for item in graph.sent if "往来次数已达上限" in item["html"]]
    assert len(notices) == 1
    with pytest.raises(OpsError):
        send(
            muse.rt,
            TEAM,
            CHANNEL,
            "还问",
            [{"id": "peer-1", "displayName": "同伴"}],
            "reply",
            root_id="root",
        )
    assert len([item for item in graph.sent if "往来次数已达上限" in item["html"]]) == 1


def test_reply_rejected_when_thread_is_too_long(tmp_path):
    graph = FakeGraph()
    muse = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    thread = muse.state.thread(TEAM, CHANNEL, "root-old", NOW)
    thread["reply_count"] = 12
    thread["last_activity"] = NOW.isoformat()
    with pytest.raises(OpsError, match="过长"):
        send(
            muse.rt,
            TEAM,
            CHANNEL,
            "还在旧线程里说",
            [{"id": "peer-1", "displayName": "同伴"}],
            "reply",
            root_id="root-old",
        )
    assert graph.posts == []
    send(
        muse.rt,
        TEAM,
        CHANNEL,
        "换一条继续",
        [{"id": "peer-1", "displayName": "同伴"}],
        "new",
        source="root-old",
    )
    assert "来源线程 root-old" in graph.posts[-1]["html"]
    assert graph.posts[-1]["team_id"] == TEAM


def test_second_assign_is_not_repeated_after_restart(tmp_path):
    graph = FakeGraph()
    leader = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    leader.state.set_role(TEAM, CHANNEL, "leader", now=NOW)
    leader.state.upsert_roster(TEAM, CHANNEL, "muse-dev", "开发", "developer")
    task_split(leader.rt, TEAM, CHANNEL, "order-1", [{"title": "实现", "role": "developer", "depends_on": []}])
    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", "muse-dev")
    sent = len(graph.sent)
    with pytest.raises(OpsError, match="不会重复"):
        task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", "muse-dev")
    assert len(graph.sent) == sent
    restored = Runtime(
        leader.settings,
        StateStore(leader.state.path),
        graph,
        leader.self_id,
        now=NOW,
    )
    with pytest.raises(OpsError, match="不会重复"):
        task_assign(restored, TEAM, CHANNEL, "order-1", "s1", "muse-dev")
    assert len(graph.sent) == sent


def test_refuse_then_reassign_and_auto_picks_lower_load(tmp_path):
    graph = FakeGraph()
    leader = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    developer = Muse(tmp_path / "developer", graph, "muse-dev", "开发")
    leader.state.set_role(TEAM, CHANNEL, "leader", now=NOW)
    developer.state.set_role(TEAM, CHANNEL, "developer", now=NOW)
    leader.state.upsert_roster(TEAM, CHANNEL, leader.self_id, leader.name, "leader")
    leader.state.upsert_roster(TEAM, CHANNEL, developer.self_id, developer.name, "developer")
    leader.state.upsert_roster(TEAM, CHANNEL, "muse-dev-b", "开发乙", "developer")
    developer.state.upsert_roster(TEAM, CHANNEL, leader.self_id, leader.name, "leader")
    task_split(leader.rt, TEAM, CHANNEL, "order-1", [{"title": "实现", "role": "developer", "depends_on": []}])
    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", developer.self_id)
    assert _relay(graph, leader, developer, "assign-1") == "queued_assignment"
    task_refuse(developer.rt, TEAM, CHANNEL, "order-1", "s1", "这不是我的接口")
    assert _mention_ids(graph.sent[-1]) == [leader.self_id]
    assert _relay(graph, developer, leader, "refuse-1") == "recorded_refuse"
    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", developer.self_id)
    leader.state.put_task(
        TEAM,
        CHANNEL,
        {
            "id": "busy",
            "root_id": "busy",
            "status": "open",
            "subtasks": [{"id": "s9", "assignee_id": developer.self_id, "status": "assigned"}],
        },
    )
    task_split(leader.rt, TEAM, CHANNEL, "order-2", [{"title": "另做", "role": "developer", "depends_on": []}])
    task_assign(leader.rt, TEAM, CHANNEL, "order-2", "s1", "auto")
    assert _mention_ids(graph.sent[-1]) == ["muse-dev-b"]


def test_channels_cli_roundtrip_hides_client_id(tmp_path, monkeypatch, capsys):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "client_id": "secret-client",
                "tenant_id": "tenant",
                "team_id": "legacy-team",
                "channel_id": "legacy-channel",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MUSE_CONFIG", str(path))
    monkeypatch.delenv("MUSE_TEAM_ID", raising=False)
    monkeypatch.delenv("MUSE_CHANNEL_ID", raising=False)
    monkeypatch.delenv("MUSE_CLIENT_ID", raising=False)
    monkeypatch.delenv("MUSE_TENANT_ID", raising=False)
    monkeypatch.delenv("MUSE_OWNERS", raising=False)
    from muse_swarm.cli import main

    assert main(["channels", "add", "team-b", "chan-b", "--owner", "owner-1"]) == 0
    saved = json.loads(path.read_text(encoding="utf-8"))
    pairs = {(item["team_id"], item["channel_id"]) for item in saved["channels"]}
    assert ("legacy-team", "legacy-channel") in pairs
    assert ("team-b", "chan-b") in pairs
    assert (path.stat().st_mode & 0o777) == 0o600
    capsys.readouterr()
    assert main(["channels", "list"]) == 0
    output = capsys.readouterr().out
    assert "team-b" in output
    assert "owner-1" in output
    assert "secret-client" not in output
    assert main(["channels", "remove", "legacy-team", "legacy-channel"]) == 0


def _roster_map(muse: Muse) -> dict[str, str]:
    return {str(person["id"]): str(person.get("role") or "") for person in muse.state.roster_of(TEAM, CHANNEL)}


def _broadcast_post(graph: FakeGraph, sender: Muse, others: list[Muse], label: str) -> None:
    item = graph.posts[-1]
    incoming = message(label, sender.self_id, sender.name, item["html"], item["mentions"])
    for other in others:
        if other.self_id == sender.self_id:
            continue
        other.handler.handle(incoming, item["team_id"], item["channel_id"], now=NOW)


def test_leader_assigns_roles_and_later_reassignment_is_enforced(tmp_path):
    graph = FakeGraph()
    leader = Muse(tmp_path / "leader", graph, "muse-leader", "组长")
    developer = Muse(tmp_path / "developer", graph, "muse-dev", "开发")
    tester = Muse(tmp_path / "tester", graph, "muse-test", "测试")
    reviewer = Muse(tmp_path / "reviewer", graph, "muse-rev", "审核")
    muses = [leader, developer, tester, reviewer]
    _claim(graph, leader, "leader", "拆任务", muses)
    prompts = Inbox(inbox_dir_for(leader.state.path)).list_events()
    assert any("请给组员分配 role" in (event.get("text") or "") for event in prompts)

    for muse, specialty, intent in (
        (developer, "实现接口", "developer"),
        (tester, "回归", "tester"),
        (reviewer, "看差异", "reviewer"),
    ):
        note = message(
            f"spec-{muse.self_id}",
            muse.self_id,
            muse.name,
            f"<p>自报专长：{specialty}，意向 {intent}</p>",
        )
        for other in muses:
            if other.self_id == muse.self_id:
                continue
            other.handler.handle(note, TEAM, CHANNEL, now=NOW)

    for muse, role, specialty in (
        (developer, "developer", "实现接口"),
        (tester, "tester", "回归"),
        (reviewer, "reviewer", "看差异"),
    ):
        before = len(graph.posts)
        role_assign(leader.rt, TEAM, CHANNEL, muse.name, role, specialty)
        assert len(graph.posts) == before + 1
        _broadcast_post(graph, leader, muses, f"role-{role}")
        assert muse.state.role_of(TEAM, CHANNEL) == role

    maps = [_roster_map(muse) for muse in muses]
    assert maps[0] == maps[1] == maps[2] == maps[3]
    assert maps[0]["muse-dev"] == "developer"
    assert maps[0]["muse-test"] == "tester"
    assert maps[0]["muse-rev"] == "reviewer"
    assert maps[0]["muse-leader"] == "leader"

    order = message(
        "order-1",
        HUMAN,
        "Alice",
        f'<p><at id="0">{leader.name}</at> 请处理登录页</p>',
        [mention(leader.self_id, leader.name)],
    )
    assert leader.handler.handle(order, TEAM, CHANNEL, now=NOW) == "ignored_no_intent"
    task_split(
        leader.rt,
        TEAM,
        CHANNEL,
        "order-1",
        [{"title": "实现", "role": "developer", "depends_on": []}],
    )
    task_assign(leader.rt, TEAM, CHANNEL, "order-1", "s1", developer.self_id)
    assert _relay(graph, leader, developer, "assign-dev") == "queued_assignment"
    task_report(developer.rt, TEAM, CHANNEL, "order-1", "s1", "实现完成")
    assert _relay(graph, developer, leader, "report-dev") == "recorded_report"
    task_deliver(leader.rt, TEAM, CHANNEL, "order-1", "登录页已完成")
    task_close(leader.rt, TEAM, CHANNEL, "order-1")

    sent_before = len(graph.sent)
    posts_before = len(graph.posts)
    forged_html, forged_mentions = build_mention_message(
        "分配角色 developer\n"
        + protocol_footer(kind="role", user=tester.self_id, role="developer", leader=developer.self_id),
        [{"id": tester.self_id, "displayName": tester.name}],
    )
    forged = message("bad-role", developer.self_id, developer.name, forged_html, forged_mentions)
    assert tester.handler.handle(forged, TEAM, CHANNEL, now=NOW) == "ignored_role_order"
    assert len(graph.sent) == sent_before
    assert len(graph.posts) == posts_before
    assert tester.state.role_of(TEAM, CHANNEL) == "tester"

    with pytest.raises(OpsError, match="leader"):
        role_assign(leader.rt, TEAM, CHANNEL, developer.name, "leader")
    assert len(graph.posts) == posts_before

    role_assign(leader.rt, TEAM, CHANNEL, developer.name, "tester", "改做测试")
    _broadcast_post(graph, leader, muses, "role-reassign")
    assert developer.state.role_of(TEAM, CHANNEL) == "tester"
    assert _roster_map(leader)["muse-dev"] == "tester"
    assert _roster_map(tester)["muse-dev"] == "tester"

    task_split(
        leader.rt,
        TEAM,
        CHANNEL,
        "order-2",
        [
            {"title": "再开发", "role": "developer", "depends_on": []},
            {"title": "再测试", "role": "tester", "depends_on": []},
        ],
    )
    with pytest.raises(OpsError, match="只能派给"):
        task_assign(leader.rt, TEAM, CHANNEL, "order-2", "s1", developer.self_id)
    task_assign(leader.rt, TEAM, CHANNEL, "order-2", "s2", developer.self_id)
    assert _mention_ids(graph.sent[-1]) == [developer.self_id]


def test_inbox_wake_and_ack(tmp_path):
    inbox = Inbox(tmp_path / "inbox", wake="false")
    event = {"id": "e1", "kind": "mention", "team_id": "t", "channel_id": "c", "task_id": "task", "text": "hi"}
    assert inbox.write(event) is True
    assert inbox.write(event) is False
    assert len(inbox.list_events()) == 1
    assert inbox.ack("e1") is True
    assert inbox.list_events() == []
