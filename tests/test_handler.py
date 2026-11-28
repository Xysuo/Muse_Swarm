from datetime import datetime, timedelta, timezone

import pytest

from muse_swarm.config import GuardSettings
from muse_swarm.graph import ClientError, RateLimitError
from muse_swarm.handler import Handler
from muse_swarm.state import StateStore
from tests.fakes import FakeGraph, mention, message

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
TEAM = "team"
CHANNEL = "channel"


def build(tmp_path, *, self_id="muse-1", members=None, guard=None, owners=None):
    graph = FakeGraph(members=members)
    state = StateStore(tmp_path / "state.json", timeout_seconds=7200)
    handler = Handler(
        graph=graph,
        state=state,
        self_id=self_id,
        guard=guard
        or GuardSettings(max_replies_per_thread=12, max_pingpong=4, thread_timeout_seconds=7200),
        owners=owners,
    )
    return graph, state, handler


def test_leader_claim_mentions_everyone_except_self_and_human(tmp_path):
    members = [
        {"id": "muse-1", "displayName": "Muse One", "userIdentityType": "aadUser"},
        {"id": "human", "displayName": "Alice", "userIdentityType": "aadUser"},
        {"id": "muse-2", "displayName": "Bob", "userIdentityType": "aadUser"},
        {"id": "muse-3", "displayName": "Cara", "userIdentityType": "aadUser"},
    ]
    graph, state, handler = build(tmp_path, members=members)
    incoming = message(
        "m1",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse One</at> 在本频道担任组长</p>",
        [mention("muse-1", "Muse One")],
    )
    assert handler.handle(incoming, TEAM, CHANNEL, now=NOW) == "claimed_leader"
    assert state.role_of(TEAM, CHANNEL) == "leader"
    assert len(graph.sent) == 1
    post = graph.sent[0]
    assert post["root_id"] == "m1"
    ids = [item["mentioned"]["user"]["id"] for item in post["mentions"]]
    assert ids == ["muse-2", "muse-3"]
    assert "muse-1" not in ids
    assert "human" not in ids
    assert '<at id="0">Bob</at>' in post["html"]
    assert post["mentions"][0]["mentionText"] == "Bob"
    assert post["mentions"][0]["mentioned"]["user"]["userIdentityType"] == "aadUser"
    stored = {item["id"]: item["status"] for item in state.channel(TEAM, CHANNEL)["members"]}
    assert stored == {"muse-2": "invited", "muse-3": "invited"}
    assert handler.handle(incoming, TEAM, CHANNEL, now=NOW) == "duplicate"
    assert len(graph.sent) == 1


def test_ignores_text_mention_and_own_messages(tmp_path):
    graph, _state, handler = build(tmp_path)
    text_only = message("m1", "human", "Alice", "<p>@Muse 在本频道担任组长</p>", [])
    assert handler.handle(text_only, TEAM, CHANNEL, now=NOW) == "ignored_not_mentioned"
    own = message(
        "m2",
        "muse-1",
        "Muse",
        "<p>在本频道担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    assert handler.handle(own, TEAM, CHANNEL, now=NOW) == "ignored_self"
    assert graph.sent == []


def test_member_claim_replies_in_same_thread_and_leader_records_it(tmp_path):
    graph, state, leader = build(
        tmp_path,
        self_id="muse-1",
        members=[
            {"id": "muse-1", "displayName": "Leader", "userIdentityType": "aadUser"},
            {"id": "human", "displayName": "Alice", "userIdentityType": "aadUser"},
            {"id": "muse-2", "displayName": "Bob", "userIdentityType": "aadUser"},
        ],
    )
    order = message(
        "root",
        "human",
        "Alice",
        "<p><at id=\"0\">Leader</at> 担任组长</p>",
        [mention("muse-1", "Leader")],
    )
    assert leader.handle(order, TEAM, CHANNEL, now=NOW) == "claimed_leader"

    invite = graph.sent[0]
    member_graph = FakeGraph()
    member_state = StateStore(tmp_path / "member.json", timeout_seconds=7200)
    member = Handler(graph=member_graph, state=member_state, self_id="muse-2")
    invited = message(
        "reply-1",
        "muse-1",
        "Leader",
        invite["html"],
        invite["mentions"],
        reply_to="root",
        created="2026-11-28T12:00:05Z",
    )
    assert member.handle(invited, TEAM, CHANNEL, now=NOW) == "claimed_member"
    assert member_state.role_of(TEAM, CHANNEL) == "member"
    assert member_graph.sent[0]["root_id"] == "root"
    mentioned = member_graph.sent[0]["mentions"][0]["mentioned"]["user"]
    assert mentioned["id"] == "muse-1"
    assert mentioned["userIdentityType"] == "aadUser"

    acceptance = message(
        "reply-2",
        "muse-2",
        "Bob",
        member_graph.sent[0]["html"],
        member_graph.sent[0]["mentions"],
        reply_to="root",
        created="2026-11-28T12:00:10Z",
    )
    before = len(graph.sent)
    assert leader.handle(acceptance, TEAM, CHANNEL, now=NOW) == "recorded_member"
    assert len(graph.sent) == before
    confirmed = {item["id"]: item["status"] for item in state.channel(TEAM, CHANNEL)["members"]}
    assert confirmed["muse-2"] == "confirmed"


def test_unstructured_hello_does_not_reply(tmp_path):
    graph, _state, handler = build(tmp_path)
    hello = message(
        "m1",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 你好</p>",
        [mention("muse-1", "Muse")],
    )
    assert handler.handle(hello, TEAM, CHANNEL, now=NOW) == "ignored_no_intent"
    assert graph.sent == []


def test_round_limit_sends_one_notice_and_other_thread_still_works(tmp_path):
    graph, _state, handler = build(
        tmp_path,
        members=[{"id": "muse-2", "displayName": "Bob", "userIdentityType": "aadUser"}],
        guard=GuardSettings(max_replies_per_thread=1, max_pingpong=4, thread_timeout_seconds=7200),
    )
    first = message(
        "root-a",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    assert handler.handle(first, TEAM, CHANNEL, now=NOW) == "claimed_leader"
    second = message(
        "root-a-reply",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
        reply_to="root-a",
        created="2026-11-28T12:01:00Z",
    )
    assert handler.handle(second, TEAM, CHANNEL, now=NOW) == "leader_already"
    notices = [item for item in graph.sent if "暂停自动回复" in item["html"]]
    assert len(notices) == 1
    third = message(
        "root-a-again",
        "muse-2",
        "Bob",
        "<p><at id=\"0\">Muse</at> 担任组员</p>",
        [mention("muse-1", "Muse")],
        reply_to="root-a",
        created="2026-11-28T12:02:00Z",
    )
    handler.handle(third, TEAM, CHANNEL, now=NOW)
    assert len([item for item in graph.sent if "暂停自动回复" in item["html"]]) == 1

    other = message(
        "root-b",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组员</p>",
        [mention("muse-1", "Muse")],
    )
    assert handler.handle(other, TEAM, CHANNEL, now=NOW) == "kept_leader"
    assert graph.sent[-1]["root_id"] == "root-b"
    assert "暂停自动回复" not in graph.sent[-1]["html"]


def test_requester_can_reopen_locked_thread(tmp_path):
    graph, state, handler = build(
        tmp_path,
        members=[{"id": "muse-2", "displayName": "Bob", "userIdentityType": "aadUser"}],
    )
    order = message(
        "root",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    handler.handle(order, TEAM, CHANNEL, now=NOW)
    assert handler.close_thread(TEAM, CHANNEL, "root", "认领完成", now=NOW) == "locked"
    assert state.thread(TEAM, CHANNEL, "root", NOW)["locked"] is True
    delivery = graph.sent[-1]
    assert delivery["mentions"][0]["mentioned"]["user"]["id"] == "human"
    assert "收口" in delivery["html"]

    stranger = message(
        "later",
        "muse-2",
        "Bob",
        "<p><at id=\"0\">Muse</at> 担任组员</p>",
        [mention("muse-1", "Muse")],
        reply_to="root",
        created="2026-11-28T13:00:00Z",
    )
    before = len(graph.sent)
    handler.handle(stranger, TEAM, CHANNEL, now=NOW + timedelta(minutes=5))
    assert len(graph.sent) == before

    follow = message(
        "follow",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
        reply_to="root",
        created="2026-11-28T13:05:00Z",
    )
    result = handler.handle(follow, TEAM, CHANNEL, now=NOW + timedelta(minutes=6))
    assert result == "leader_already"
    assert state.thread(TEAM, CHANNEL, "root", NOW)["locked"] is False
    assert len(graph.sent) == before + 1


def test_member_list_failure_still_claims_leader(tmp_path):
    graph, state, handler = build(tmp_path)

    def explode(_team_id, _channel_id):
        raise ClientError(403, "Forbidden", "no consent")

    graph.list_members = explode
    incoming = message(
        "m1",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    assert handler.handle(incoming, TEAM, CHANNEL, now=NOW) == "claimed_leader_members_unavailable"
    assert state.role_of(TEAM, CHANNEL) == "leader"
    assert "暂时无法拉取" in graph.sent[0]["html"]
    assert graph.sent[0]["mentions"] == []


def test_send_403_keeps_role_and_marks_processed(tmp_path):
    graph, state, handler = build(tmp_path, members=[])

    def denied(*_args, **_kwargs):
        raise ClientError(403, "ErrorAccessDenied", "denied")

    graph.send_reply = denied
    incoming = message(
        "m1",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    handler.handle(incoming, TEAM, CHANNEL, now=NOW)
    assert state.role_of(TEAM, CHANNEL) == "leader"
    assert state.is_processed("m1") is True
    assert StateStore(state.path).role_of(TEAM, CHANNEL) == "leader"


def test_invite_429_does_not_repeat_the_first_batch(tmp_path):
    others = [
        {"id": f"u{index}", "displayName": f"U{index}", "userIdentityType": "aadUser"}
        for index in range(21)
    ]
    members = [
        {"id": "muse-1", "displayName": "Muse", "userIdentityType": "aadUser"},
        {"id": "human", "displayName": "Alice", "userIdentityType": "aadUser"},
        *others,
    ]
    graph, state, handler = build(tmp_path, members=members)
    calls = {"n": 0}
    original = graph.send_reply

    def send(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RateLimitError(3)
        return original(*args, **kwargs)

    graph.send_reply = send
    incoming = message(
        "m1",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    with pytest.raises(RateLimitError):
        handler.handle(incoming, TEAM, CHANNEL, now=NOW)
    assert state.role_of(TEAM, CHANNEL) == "leader"
    assert len(state.member_ids(TEAM, CHANNEL)) == 20
    reloaded = StateStore(state.path)
    assert reloaded.role_of(TEAM, CHANNEL) == "leader"
    assert len(reloaded.member_ids(TEAM, CHANNEL)) == 20
    first_ids = {item["mentioned"]["user"]["id"] for item in graph.sent[0]["mentions"]}
    handler.handle(incoming, TEAM, CHANNEL, now=NOW)
    second_ids = {item["mentioned"]["user"]["id"] for item in graph.sent[1]["mentions"]}
    assert first_ids.isdisjoint(second_ids)
    assert second_ids == {"u20"}


def test_only_humans_on_the_allowlist_can_assign_leader(tmp_path):
    graph, state, handler = build(tmp_path, owners={"owner-1"})
    human = message(
        "m1",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    human["from"]["user"]["userIdentityType"] = "aadUser"
    assert handler.handle(human, TEAM, CHANNEL, now=NOW) == "ignored_not_owner"
    assert state.role_of(TEAM, CHANNEL) is None

    app = message(
        "m2",
        "bot",
        "Bot",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    app["from"]["user"]["userIdentityType"] = "application"
    assert handler.handle(app, TEAM, CHANNEL, now=NOW) == "ignored_not_owner"

    owner = message(
        "m3",
        "owner-1",
        "Owner",
        "<p><at id=\"0\">Muse</at> 担任组长</p>",
        [mention("muse-1", "Muse")],
    )
    owner["from"]["user"]["userIdentityType"] = "aadUser"
    assert handler.handle(owner, TEAM, CHANNEL, now=NOW) == "claimed_leader_solo"
    assert state.role_of(TEAM, CHANNEL) == "leader"


def test_member_roster_only_keeps_invited_people(tmp_path):
    graph, state, handler = build(tmp_path)
    state.set_role(TEAM, CHANNEL, "leader", now=NOW)
    state.save()
    stranger = message("m1", "stranger", "Sam", "<p>我已认领本频道组员身份。</p>", [mention("muse-1", "Muse")])
    assert handler.handle(stranger, TEAM, CHANNEL, now=NOW) == "ignored_not_invited"
    assert state.member_ids(TEAM, CHANNEL) == set()

    state.upsert_member(TEAM, CHANNEL, "bob", "Bob", "invited")
    state.save()
    invited = message("m2", "bob", "Bob", "<p>我已认领本频道组员身份。</p>", [mention("muse-1", "Muse")])
    assert handler.handle(invited, TEAM, CHANNEL, now=NOW) == "recorded_member"
    assert state.member_status(TEAM, CHANNEL, "bob") == "confirmed"
