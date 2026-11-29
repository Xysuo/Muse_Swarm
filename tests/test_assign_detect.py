"""Assign replies must be seen even when the root was not @ this Muse."""

from __future__ import annotations

from datetime import datetime, timezone

from muse_swarm.config import ChannelRef, GuardSettings, Settings
from muse_swarm.handler import Handler, describe_message
from muse_swarm.inbox import Inbox, inbox_dir_for
from muse_swarm.poller import Poller
from muse_swarm.protocol import parse_footer
from muse_swarm.state import StateStore
from tests.fakes import FakeGraph, mention, message

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
TEAM = "team"
CHANNEL = "channel"
LEADER = "4b35170b-3cec-44cb-ace7-18d1b02265ed"
MEMBER = "a1b2c3d4-e5f6-7890-abcd-ef1234567890"

HTML = (
    "<div>"
    "<p>分析今日澳大利亚选举新闻&nbsp;&#91;&#91;muse kind=assign "
    f"task=1795924178611 sub=s1 role=researcher leader={LEADER} "
    f"to={MEMBER.upper()}&#93;&#93;&nbsp;"
    '<at id="0">Muse 2</at></p>'
    "</div>"
)
SPLIT_HTML = (
    "<p>分析今日澳大利亚选举新闻 [[muse kind=assign task=1795924178611</p>"
    f"<p>sub=s1 role=researcher leader={LEADER} to={MEMBER}]] "
    '<at id="0">Muse 2</at></p>'
)


def _graph_mention() -> dict:
    return {
        "id": 0,
        "mentionText": "Muse 2",
        "mentioned": {
            "user": {
                "id": MEMBER,
                "displayName": "Muse 2",
                "userIdentityType": "aadUser",
            }
        },
    }


def test_footer_survives_teams_html_and_to_matches_ignoring_case():
    footer = parse_footer(HTML)
    assert footer["kind"] == "assign"
    assert footer["task"] == "1795924178611"
    assert footer["sub"] == "s1"
    assert footer["to"] == MEMBER.upper()
    assert parse_footer(SPLIT_HTML)["to"] == MEMBER
    text = describe_message(
        message("assign-1", LEADER, "Muse 1", HTML, [_graph_mention()], reply_to="root"),
        MEMBER.lower(),
    )
    assert "会当作派给本机的派单" in text
    assert "Muse 2" in text


def test_assign_without_mentions_still_lands_when_to_matches(tmp_path):
    graph = FakeGraph()
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef(TEAM, CHANNEL)],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    state = StateStore(settings.state_path)
    state.set_role(TEAM, CHANNEL, "researcher")
    state.save()
    handler = Handler(graph=graph, state=state, self_id=MEMBER, guard=settings.guard)
    incoming = message(
        "assign-1",
        LEADER,
        "Muse 1",
        HTML,
        [],
        reply_to="root",
        created="2026-11-28T11:50:00Z",
    )
    assert handler.handle(incoming, TEAM, CHANNEL, now=NOW) == "queued_assignment"
    task = state.get_task(TEAM, CHANNEL, "1795924178611")
    assert task is not None
    assert task["subtasks"][0]["assignee_id"] == MEMBER
    stored = Inbox(inbox_dir_for(state.path)).list_events()
    assert stored[-1]["kind"] == "assignment"


def test_missing_mentions_are_loaded_by_message_id(tmp_path):
    graph = FakeGraph()
    full = message(
        "hello",
        "human",
        "Alice",
        '<p><at id="0">Muse 2</at> 看一下</p>',
        [mention(MEMBER, "Muse 2")],
        created="2026-11-28T11:49:00Z",
    )
    graph.messages = [full]
    bare = message(
        "hello",
        "human",
        "Alice",
        '<p><at id="0">Muse 2</at> 看一下</p>',
        [],
        created="2026-11-28T11:49:00Z",
    )
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef(TEAM, CHANNEL)],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    state = StateStore(settings.state_path)
    state.data["self_id"] = MEMBER
    handler = Handler(graph=graph, state=state, self_id=MEMBER, guard=settings.guard)
    assert handler.handle(bare, TEAM, CHANNEL, now=NOW) != "ignored_not_mentioned"


def test_unmentioned_root_replies_are_scanned_when_last_modified_stays(tmp_path):
    graph = FakeGraph()
    root = message(
        "root",
        "human",
        "Alice",
        f'<p><at id="0">Muse 1</at> 看选举新闻</p>',
        [mention(LEADER, "Muse 1")],
        created="2026-11-28T11:49:00Z",
    )
    root["lastModifiedDateTime"] = "2026-11-28T11:49:00Z"
    graph.messages = [root]
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef(TEAM, CHANNEL)],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    state = StateStore(settings.state_path)
    state.set_role(TEAM, CHANNEL, "researcher")
    state.data["self_id"] = MEMBER
    state.save()
    poller = Poller(
        settings,
        graph,
        Handler(graph=graph, state=state, self_id=MEMBER, guard=settings.guard),
        state,
    )
    assert poller.poll_once(now=NOW) == 1
    assert "root" not in (state.data.get("threads") or {}).get(TEAM, {}).get(CHANNEL, {})
    assert state.get_task(TEAM, CHANNEL, "1795924178611") is None

    root["lastModifiedDateTime"] = "2026-11-28T11:49:00Z"
    graph.replies["root"] = [
        message(
            "ack",
            LEADER,
            "Muse 1",
            "<p>收到，我来拆。</p>",
            [],
            reply_to="root",
            created="2026-11-28T11:50:00Z",
        ),
        message(
            "assign-1",
            LEADER,
            "Muse 1",
            HTML,
            [_graph_mention()],
            reply_to="root",
            created="2026-11-28T11:50:05Z",
        ),
    ]
    assert poller.poll_once(now=NOW) >= 1
    task = state.get_task(TEAM, CHANNEL, "1795924178611")
    assert task is not None
    assert task["subtasks"][0]["status"] == "assigned"
    assert task["subtasks"][0]["assignee_id"] == MEMBER
    kinds = [item["kind"] for item in Inbox(inbox_dir_for(state.path)).list_events()]
    assert "assignment" in kinds


def test_loose_leader_phrases_are_recognized():
    from muse_swarm.commands import intent_for_user, ASSIGN_LEADER, ASSIGN_MEMBER

    # Formal still works
    assert intent_for_user("担任组长", "").kind == ASSIGN_LEADER
    # Loose spoken forms
    assert intent_for_user("叫你组长", "").kind == ASSIGN_LEADER
    assert intent_for_user("你当组长", "").kind == ASSIGN_LEADER
    assert intent_for_user("做组长", "").kind == ASSIGN_LEADER
    assert intent_for_user("当上组长", "").kind == ASSIGN_LEADER
    # Short role word
    assert intent_for_user("组长", "").kind == ASSIGN_LEADER
    # Member forms
    assert intent_for_user("担任组员", "").kind == ASSIGN_MEMBER
    assert intent_for_user("叫你组员", "").kind == ASSIGN_MEMBER
    assert intent_for_user("组员", "").kind == ASSIGN_MEMBER


def test_name_address_without_at():
    from muse_swarm.mentions import addressed_by_name
    assert addressed_by_name("Muse 3 你看一下", "Muse 3", False)
    assert addressed_by_name("组长，这个怎么处理", "Muse 1", True)
    assert not addressed_by_name("请做好调研后汇报给组长", "Muse 1", True)
    assert not addressed_by_name("今天天气不错", "Muse 3", False)
