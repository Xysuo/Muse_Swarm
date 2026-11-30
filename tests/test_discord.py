"""Tests for Discord message normalization and client helpers."""

from muse_swarm.discord_client import normalize_discord_message, _html_to_discord


def test_normalize_basic_message():
    raw = {
        "id": "123",
        "content": "hello @Muse",
        "author": {"id": "u1", "username": "alice"},
        "mentions": [{"id": "u2", "username": "muse"}],
        "timestamp": "2026-01-01T00:00:00+00:00",
        "channel_id": "c1",
        "guild_id": "g1",
    }
    msg = normalize_discord_message(raw)
    assert msg["id"] == "123"
    assert "hello" in msg["body"]["content"]
    assert msg["from"]["user"]["id"] == "u1"
    assert msg["from"]["user"]["displayName"] == "alice"
    assert len(msg["mentions"]) == 1
    assert msg["mentions"][0]["mentioned"]["user"]["id"] == "u2"
    assert msg["channel_id"] == "c1"
    assert msg["guild_id"] == "g1"


def test_normalize_reply_reference():
    raw = {
        "id": "456",
        "content": "ok",
        "author": {"id": "u1", "username": "bob"},
        "message_reference": {"message_id": "123"},
        "channel_id": "c1",
    }
    msg = normalize_discord_message(raw)
    assert msg["replyToId"] == "123"


def test_normalize_attachments():
    raw = {
        "id": "789",
        "content": "",
        "author": {"id": "u1", "username": "carol"},
        "attachments": [{"id": "a1", "filename": "log.txt", "url": "https://cdn/log.txt", "size": 12}],
        "channel_id": "c1",
    }
    msg = normalize_discord_message(raw)
    assert msg["attachments"][0]["name"] == "log.txt"
    assert msg["attachments"][0]["url"] == "https://cdn/log.txt"


def test_html_to_discord_mention():
    html = '请 <at id="0">alice</at> 看看'
    mentions = [
        {
            "id": 0,
            "mentioned": {"user": {"id": "999"}},
        }
    ]
    text = _html_to_discord(html, mentions)
    assert "<@999>" in text
    assert "alice" not in text or "<@" in text
