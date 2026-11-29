"""Shared fixtures for handler and poller tests."""

from __future__ import annotations

from typing import Any


def mention(user_id: str, name: str, mention_id: int = 0) -> dict[str, Any]:
    return {
        "id": mention_id,
        "mentionText": name,
        "mentioned": {
            "user": {
                "id": user_id,
                "displayName": name,
                "userIdentityType": "aadUser",
            }
        },
    }


def message(
    message_id: str,
    sender_id: str,
    sender_name: str,
    content: str,
    mentions: list[dict[str, Any]] | None = None,
    *,
    reply_to: str | None = None,
    created: str = "2026-11-28T12:00:00Z",
) -> dict[str, Any]:
    return {
        "id": message_id,
        "replyToId": reply_to,
        "createdDateTime": created,
        "from": {"user": {"id": sender_id, "displayName": sender_name}},
        "body": {"contentType": "html", "content": content},
        "mentions": mentions or [],
    }


class FakeGraph:
    def __init__(self, members: list[dict[str, Any]] | None = None) -> None:
        self.members = members or []
        self.sent: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.replies: dict[str, list[dict[str, Any]]] = {}

    def list_members(self, team_id: str, channel_id: str | None = None) -> list[dict[str, Any]]:
        return list(self.members)

    def list_messages(self, team_id: str, channel_id: str, top: int = 50) -> list[dict[str, Any]]:
        return list(self.messages)

    def list_replies(self, team_id: str, channel_id: str, root_id: str) -> list[dict[str, Any]]:
        return list(self.replies.get(root_id) or [])

    def send_reply(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        html: str,
        mentions: list[dict[str, Any]] | None = None,
    ) -> dict[str, str]:
        self.sent.append(
            {
                "team_id": team_id,
                "channel_id": channel_id,
                "root_id": root_id,
                "html": html,
                "mentions": mentions or [],
            }
        )
        return {"id": f"sent-{len(self.sent)}"}

    def send_message(
        self,
        team_id: str,
        channel_id: str,
        html: str,
        mentions: list[dict[str, Any]] | None = None,
    ) -> dict[str, str]:
        self.posts.append(
            {
                "team_id": team_id,
                "channel_id": channel_id,
                "html": html,
                "mentions": mentions or [],
            }
        )
        return {"id": f"post-{len(self.posts)}"}

    def get_channel_message(self, team_id: str, channel_id: str, message_id: str) -> dict[str, Any]:
        for item in self.messages:
            if str(item.get("id") or "") == message_id:
                return item
        return {"id": message_id, "body": {"content": ""}, "mentions": []}

    def get_reply(self, team_id: str, channel_id: str, root_id: str, reply_id: str) -> dict[str, Any]:
        for item in self.replies.get(root_id) or []:
            if str(item.get("id") or "") == reply_id:
                return item
        return {
            "id": reply_id,
            "replyToId": root_id,
            "body": {"content": ""},
            "mentions": [],
        }
