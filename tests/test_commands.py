from muse_swarm.commands import (
    ANNOUNCE_MEMBER,
    ASSIGN_LEADER,
    ASSIGN_MEMBER,
    NONE,
    Intent,
    KeywordCommandParser,
    intent_for_user,
    parse_intent,
    role_bindings,
)
from muse_swarm.mentions import build_mention_message
from muse_swarm import texts


def test_chinese_and_english_role_assignment():
    assert parse_intent("在本频道担任组长").kind == ASSIGN_LEADER
    assert parse_intent("请你担任组员").kind == ASSIGN_MEMBER
    assert parse_intent("Please act as the leader").kind == ASSIGN_LEADER
    assert parse_intent("please act as a member").kind == ASSIGN_MEMBER
    assert parse_intent("<p>在本频道担任组长</p>").kind == ASSIGN_LEADER


def test_first_person_claim_is_not_an_order():
    assert parse_intent("我已认领本频道组员身份，听候安排。").kind == ANNOUNCE_MEMBER
    assert parse_intent("我是组长").kind == NONE
    assert parse_intent("I am a member").kind == ANNOUNCE_MEMBER
    assert parse_intent("I am the leader").kind == NONE


def test_leader_invite_reads_as_member_assignment():
    html, _mentions = build_mention_message(
        texts.LEADER_INVITE_PREFIX,
        [{"id": "bob", "displayName": "Bob"}],
    )
    assert parse_intent(html).kind == ASSIGN_MEMBER


def test_member_reply_reads_as_announcement():
    html, _mentions = build_mention_message(
        texts.MEMBER_CLAIM_PREFIX,
        [{"id": "lead", "displayName": "Leader"}],
        suffix=texts.MEMBER_CLAIM_SUFFIX,
    )
    assert parse_intent(html).kind == ANNOUNCE_MEMBER


def test_ambiguous_or_negative_is_ignored():
    assert parse_intent("担任组长并担任组员").kind == NONE
    assert parse_intent("不要担任组长").kind == NONE
    assert parse_intent("今天的新闻看了吗").kind == NONE
    assert parse_intent("@Muse 你好").kind == NONE


def test_assignment_requires_a_fixed_gap_and_binds_each_mention():
    assert parse_intent("你是本频道的组长").kind == ASSIGN_LEADER
    assert parse_intent("请任命 Muse1 为组长").kind == ASSIGN_LEADER
    groups = role_bindings("Muse 1 担任组长，Muse2 担任组员")
    assert [role for role, _users in groups] == [ASSIGN_LEADER, ASSIGN_MEMBER]

    plain = role_bindings("@A 担任组长，@B @C 担任组员")
    assert plain == [(ASSIGN_LEADER, ("A",)), (ASSIGN_MEMBER, ("B", "C"))]

    text = '<at id="0">A</at> 担任组长，<at id="1">B</at> <at id="2">C</at> 担任组员'
    mentions = [
        {"id": 0, "mentioned": {"user": {"id": "user-a"}}},
        {"id": 1, "mentioned": {"user": {"id": "user-b"}}},
        {"id": 2, "mentioned": {"user": {"id": "user-c"}}},
    ]
    assert role_bindings(text, mentions) == [
        (ASSIGN_LEADER, ("user-a",)),
        (ASSIGN_MEMBER, ("user-b", "user-c")),
    ]
    assert intent_for_user(text, "user-a", mentions).kind == ASSIGN_LEADER
    assert intent_for_user(text, "user-c", mentions).kind == ASSIGN_MEMBER
    assert parse_intent(text).kind == NONE


def test_loose_leader_phrases_are_not_assignments():
    for text in (
        "@Muse2 请做好调研后汇报给组长",
        "做完后交给组长",
        "当前频道的组长是 Muse1",
        "成为组长之前先查一下新闻",
    ):
        assert parse_intent(text).kind == NONE
        assert role_bindings(text) == []


def test_keyword_wins_over_classifier():
    class Stub:
        def __init__(self) -> None:
            self.calls = 0

        def classify(self, text: str) -> Intent:
            self.calls += 1
            return Intent(ASSIGN_MEMBER)

    stub = Stub()
    parser = KeywordCommandParser(classifier=stub)
    assert parser.parse("在本频道担任组长").kind == ASSIGN_LEADER
    assert stub.calls == 0
    assert parser.parse("这句话没有身份关键词").kind == ASSIGN_MEMBER
    assert stub.calls == 1
