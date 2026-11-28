from muse_swarm.commands import (
    ANNOUNCE_LEADER,
    ANNOUNCE_MEMBER,
    ASSIGN_LEADER,
    ASSIGN_MEMBER,
    NONE,
    Intent,
    KeywordCommandParser,
    parse_intent,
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
    assert parse_intent("我是组长").kind == ANNOUNCE_LEADER
    assert parse_intent("I am a member").kind == ANNOUNCE_MEMBER
    assert parse_intent("I am the leader").kind == ANNOUNCE_LEADER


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
