from muse_swarm.mentions import (
    build_mention_message,
    html_to_text,
    mentions_user,
    normalize_member,
)


def test_mentions_user_uses_id_not_text():
    message = {
        "body": {"content": '<at id="0">Muse</at> 担任组长'},
        "mentions": [
            {
                "id": 0,
                "mentionText": "Muse",
                "mentioned": {
                    "user": {
                        "id": "real-id",
                        "displayName": "Muse",
                        "userIdentityType": "aadUser",
                    }
                },
            }
        ],
    }
    assert mentions_user(message, "real-id") is True
    assert mentions_user(message, "someone-else") is False


def test_text_and_tag_mentions_do_not_count():
    message = {
        "body": {"content": "@Muse 担任组长"},
        "mentions": [
            {
                "id": 0,
                "mentionText": "Everyone",
                "mentioned": {"conversation": {"id": "conv"}},
            }
        ],
    }
    assert mentions_user(message, "real-id") is False
    bare = {"body": {"content": "@Muse 担任组长"}, "mentions": []}
    assert mentions_user(bare, "real-id") is False


def test_build_mention_message_graph_shape():
    html, mentions = build_mention_message(
        "请以下成员担任组员：",
        [
            {"id": "user-1", "displayName": "Bob", "userIdentityType": "aadUser"},
            {"id": "user-1", "displayName": "Bob"},
            {"id": "user-2", "displayName": "Cara"},
        ],
    )
    assert html == '<p>请以下成员担任组员： <at id="0">Bob</at> <at id="1">Cara</at></p>'
    assert mentions == [
        {
            "id": 0,
            "mentionText": "Bob",
            "mentioned": {
                "user": {
                    "id": "user-1",
                    "displayName": "Bob",
                    "userIdentityType": "aadUser",
                }
            },
        },
        {
            "id": 1,
            "mentionText": "Cara",
            "mentioned": {
                "user": {
                    "id": "user-2",
                    "displayName": "Cara",
                    "userIdentityType": "aadUser",
                }
            },
        },
    ]
    assert html_to_text(html) == "请以下成员担任组员："


def test_display_name_is_escaped_inside_the_at_tag():
    html, mentions = build_mention_message("邀请", [{"id": "user-1", "displayName": "A & B"}])
    assert '<at id="0">A &amp; B</at>' in html
    assert mentions[0]["mentionText"] == "A & B"


def test_normalize_member_uses_aad_user_id():
    member = normalize_member(
        {
            "id": "membership-id",
            "userId": "aad-user",
            "displayName": "Bob",
        }
    )
    assert member == {
        "id": "aad-user",
        "displayName": "Bob",
        "userIdentityType": "aadUser",
    }
    assert normalize_member({"id": "only-membership"}) is None
