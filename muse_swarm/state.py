"""JSON state isolated by team, channel, and thread root id."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from muse_swarm.guard import parse_dt
from muse_swarm.secure import secure_write_text

PROCESSED_CAP = 5000


def _now() -> datetime:
    return datetime.now(timezone.utc)


class StateStore:
    def __init__(self, path: Any, *, timeout_seconds: int = 7200) -> None:
        self.path = path
        self.timeout_seconds = timeout_seconds
        self.data: dict[str, Any] = {}
        self._processed: set[str] = set()
        self.reload()

    def reload(self) -> None:
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                loaded = {}
            self.data = loaded if isinstance(loaded, dict) else {}
        else:
            self.data = {}
        self.data.setdefault("schema_version", 1)
        self.data.setdefault("processed", [])
        self.data.setdefault("channels", {})
        self.data.setdefault("threads", {})
        if not isinstance(self.data["processed"], list):
            self.data["processed"] = []
        self._processed = {
            item["id"] for item in self.data["processed"] if isinstance(item, dict) and item.get("id")
        }

    def save(self) -> None:
        secure_write_text(
            self.path,
            json.dumps(self.data, ensure_ascii=False, indent=2),
        )

    def ensure_ignore_before(self, now: datetime, skew_seconds: int) -> None:
        if not self.data.get("ignore_before"):
            start = now - timedelta(seconds=max(0, skew_seconds))
            self.data["ignore_before"] = start.isoformat()
            self.save()

    def ignore_before(self) -> datetime | None:
        return parse_dt(self.data.get("ignore_before"))

    def is_processed(self, message_id: str | None) -> bool:
        return bool(message_id) and message_id in self._processed

    def processed_ids(self) -> set[str]:
        return set(self._processed)

    def mark_processed(self, message_id: str | None, created: str | None = None) -> None:
        if not message_id or message_id in self._processed:
            return
        self._processed.add(message_id)
        self.data["processed"].append({"id": message_id, "ts": created or _now().isoformat()})
        overflow = len(self.data["processed"]) - PROCESSED_CAP
        if overflow > 0:
            dropped = self.data["processed"][:overflow]
            self.data["processed"] = self.data["processed"][overflow:]
            for item in dropped:
                if isinstance(item, dict) and item.get("id"):
                    self._processed.discard(item["id"])

    def channel(self, team_id: str, channel_id: str) -> dict[str, Any]:
        team = self.data["channels"].setdefault(team_id, {})
        node = team.get(channel_id)
        if not isinstance(node, dict):
            node = {
                "role": None,
                "claimed_at": None,
                "requester_id": None,
                "requester_name": None,
                "members": [],
            }
            team[channel_id] = node
        node.setdefault("members", [])
        return node

    def role_of(self, team_id: str, channel_id: str) -> str | None:
        team = self.data["channels"].get(team_id) or {}
        node = team.get(channel_id) or {}
        role = node.get("role")
        return role or None

    def set_role(
        self,
        team_id: str,
        channel_id: str,
        role: str,
        *,
        requester_id: str | None = None,
        requester_name: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        node = self.channel(team_id, channel_id)
        node["role"] = role
        node["claimed_at"] = (now or _now()).isoformat()
        if requester_id:
            node["requester_id"] = requester_id
            node["requester_name"] = requester_name
        return node

    def upsert_member(
        self,
        team_id: str,
        channel_id: str,
        user_id: str,
        display_name: str,
        status: str,
        *,
        user_identity_type: str = "aadUser",
    ) -> None:
        node = self.channel(team_id, channel_id)
        for member in node["members"]:
            if member.get("id") == user_id:
                member["displayName"] = display_name or member.get("displayName")
                member["status"] = status
                member["userIdentityType"] = user_identity_type or member.get("userIdentityType")
                return
        node["members"].append(
            {
                "id": user_id,
                "displayName": display_name,
                "userIdentityType": user_identity_type,
                "status": status,
            }
        )

    def member_ids(self, team_id: str, channel_id: str) -> set[str]:
        node = self.channel(team_id, channel_id)
        return {str(item.get("id")) for item in node["members"] if item.get("id")}

    def thread(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        now: datetime,
    ) -> dict[str, Any]:
        team = self.data["threads"].setdefault(team_id, {})
        channel = team.setdefault(channel_id, {})
        node = channel.get(root_id)
        if not isinstance(node, dict):
            node = {
                "reply_count": 0,
                "pingpong": {},
                "locked": False,
                "locked_at": None,
                "blocked_reason": None,
                "notice_sent": False,
                "requester_id": None,
                "requester_name": None,
                "last_activity": now.isoformat(),
                "created_at": now.isoformat(),
                "timeout_seconds": self.timeout_seconds,
            }
            channel[root_id] = node
        node.setdefault("pingpong", {})
        node.setdefault("timeout_seconds", self.timeout_seconds)
        return node

    def recent_thread_ids(
        self,
        team_id: str,
        channel_id: str,
        now: datetime,
        lookback_hours: int,
    ) -> list[str]:
        channel = (self.data["threads"].get(team_id) or {}).get(channel_id) or {}
        cutoff = now - timedelta(hours=lookback_hours)
        found = []
        for root_id, thread in channel.items():
            if not isinstance(thread, dict):
                continue
            last = parse_dt(thread.get("last_activity"))
            if last is not None and last >= cutoff:
                found.append(root_id)
        return found
