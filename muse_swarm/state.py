"""JSON state isolated by team, channel, and thread root id."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from muse_swarm.guard import parse_dt
from muse_swarm.logging_setup import get_logger
from muse_swarm.secure import secure_write_text

PROCESSED_CAP = 5000
logger = get_logger()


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
        loaded: dict[str, Any] = {}
        had_content = False
        if self.path.is_file():
            try:
                raw = self.path.read_text(encoding="utf-8")
            except OSError as exc:
                logger.error("无法读取状态文件 %s：%s", self.path, exc)
                raw = ""
            if raw:
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as exc:
                    self._backup_corrupt(raw, exc)
                    parsed = {}
                if not isinstance(parsed, dict):
                    self._backup_corrupt(raw, "状态文件不是 JSON 对象")
                    parsed = {}
                loaded = parsed
        had_content = bool(loaded)
        self.data = loaded
        self.data.setdefault("schema_version", 1)
        self.data.setdefault("processed", [])
        self.data.setdefault("channels", {})
        self.data.setdefault("threads", {})
        self.data.setdefault("cursors", {})
        self.data.setdefault("tasks", {})
        if not isinstance(self.data["processed"], list):
            self.data["processed"] = []
        if not isinstance(self.data["tasks"], dict):
            self.data["tasks"] = {}
        self._processed = {
            item["id"] for item in self.data["processed"] if isinstance(item, dict) and item.get("id")
        }
        version = self.data.get("schema_version") or 1
        try:
            version = int(version)
        except (TypeError, ValueError):
            version = 1
        # Only an existing, successfully parsed file is migrated and written
        # back. A brand-new store stays in memory at schema 2 until something
        # else saves it, so tests that expect no file yet still pass.
        if self.path.is_file() and had_content and version < 2:
            self._migrate_v2()
        else:
            self.data["schema_version"] = 2

    def save(self) -> None:
        secure_write_text(
            self.path,
            json.dumps(self.data, ensure_ascii=False, indent=2),
        )

    def _migrate_v2(self) -> None:
        logger.info("状态 schema 迁移到 2，保留原有角色、线程和游标")
        self.data["schema_version"] = 2
        self.data.setdefault("tasks", {})
        channels = self.data.get("channels") or {}
        if isinstance(channels, dict):
            for team in channels.values():
                if not isinstance(team, dict):
                    continue
                for node in team.values():
                    if isinstance(node, dict):
                        node.setdefault("roster", [])
        self.save()

    def _backup_corrupt(self, raw: str, reason: object) -> None:
        backup = self.path.with_name(self.path.name + ".bad")
        logger.error("状态文件损坏，已备份到 %s：%s", backup, reason)
        try:
            secure_write_text(backup, raw)
        except OSError as exc:
            logger.error("无法备份损坏的状态文件：%s", exc)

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
        node.setdefault("roster", [])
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

    def member_status(self, team_id: str, channel_id: str, user_id: str) -> str | None:
        node = self.channel(team_id, channel_id)
        for member in node["members"]:
            if str(member.get("id") or "") == user_id:
                status = member.get("status")
                return str(status) if status else None
        return None

    def reply_cursor(self, team_id: str, channel_id: str) -> datetime | None:
        node = ((self.data.get("cursors") or {}).get(team_id) or {}).get(channel_id) or {}
        return parse_dt(node.get("replies") if isinstance(node, dict) else None)

    def set_reply_cursor(self, team_id: str, channel_id: str, when: datetime) -> None:
        current = self.reply_cursor(team_id, channel_id)
        if current is not None and when <= current:
            return
        team = self.data.setdefault("cursors", {}).setdefault(team_id, {})
        node = team.setdefault(channel_id, {})
        node["replies"] = when.isoformat()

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

    def upsert_roster(
        self,
        team_id: str,
        channel_id: str,
        user_id: str,
        display_name: str,
        role: str,
        specialty: str = "",
    ) -> None:
        node = self.channel(team_id, channel_id)
        roster = node.setdefault("roster", [])
        for person in roster:
            if person.get("id") == user_id:
                if display_name:
                    person["displayName"] = display_name
                person["role"] = role
                if specialty:
                    person["specialty"] = specialty
                return
        roster.append(
            {
                "id": user_id,
                "displayName": display_name or user_id,
                "role": role,
                "specialty": specialty or "",
                "intent": "",
            }
        )

    def note_intent(
        self,
        team_id: str,
        channel_id: str,
        user_id: str,
        display_name: str,
        intent: str = "",
        specialty: str = "",
    ) -> None:
        """Record a wished role or specialty without changing the official role."""
        node = self.channel(team_id, channel_id)
        roster = node.setdefault("roster", [])
        for person in roster:
            if person.get("id") == user_id:
                if display_name:
                    person["displayName"] = display_name
                if intent:
                    person["intent"] = intent
                if specialty:
                    person["specialty"] = specialty
                return
        roster.append(
            {
                "id": user_id,
                "displayName": display_name or user_id,
                "role": "",
                "specialty": specialty or "",
                "intent": intent or "",
            }
        )

    def record_designation(
        self,
        team_id: str,
        channel_id: str,
        leader_id: str,
        by_id: str,
        by_name: str,
    ) -> None:
        node = self.channel(team_id, channel_id)
        node["designated_leader_id"] = leader_id
        node["designated_by_id"] = by_id
        node["designated_by_name"] = by_name

    def roster_of(self, team_id: str, channel_id: str) -> list[dict[str, Any]]:
        team = (self.data.get("channels") or {}).get(team_id) or {}
        node = team.get(channel_id) if isinstance(team, dict) else None
        if not isinstance(node, dict):
            return []
        roster = node.get("roster") or []
        return [item for item in roster if isinstance(item, dict)]

    def tasks_bucket(self, team_id: str, channel_id: str) -> dict[str, Any]:
        root = self.data.setdefault("tasks", {})
        team = root.setdefault(team_id, {})
        bucket = team.setdefault(channel_id, {})
        if not isinstance(bucket, dict):
            bucket = {}
            team[channel_id] = bucket
        return bucket

    def get_task(self, team_id: str, channel_id: str, task_id: str) -> dict[str, Any] | None:
        bucket = ((self.data.get("tasks") or {}).get(team_id) or {}).get(channel_id) or {}
        if not isinstance(bucket, dict):
            return None
        task = bucket.get(task_id)
        return task if isinstance(task, dict) else None

    def put_task(self, team_id: str, channel_id: str, task: dict[str, Any]) -> None:
        task_id = str(task.get("id") or "")
        if not task_id:
            raise ValueError("task id is required")
        self.tasks_bucket(team_id, channel_id)[task_id] = task

    def task_on_root(self, team_id: str, channel_id: str, root_id: str) -> dict[str, Any] | None:
        direct = self.get_task(team_id, channel_id, root_id)
        if direct is not None:
            return direct
        bucket = ((self.data.get("tasks") or {}).get(team_id) or {}).get(channel_id) or {}
        if not isinstance(bucket, dict):
            return None
        for task in bucket.values():
            if isinstance(task, dict) and task.get("root_id") == root_id:
                return task
        return None

    def iter_tasks(self):
        root = self.data.get("tasks") or {}
        if not isinstance(root, dict):
            return
        for team_id, channels in root.items():
            if not isinstance(channels, dict):
                continue
            for channel_id, tasks in channels.items():
                if not isinstance(tasks, dict):
                    continue
                for task in tasks.values():
                    if isinstance(task, dict):
                        yield str(team_id), str(channel_id), task

    def recent_thread_ids(
        self,
        team_id: str,
        channel_id: str,
        now: datetime,
        lookback_hours: int,
        limit: int | None = None,
    ) -> list[str]:
        channel = (self.data["threads"].get(team_id) or {}).get(channel_id) or {}
        cutoff = now - timedelta(hours=lookback_hours)
        found: list[tuple[datetime, str]] = []
        for root_id, thread in channel.items():
            if not isinstance(thread, dict):
                continue
            last = parse_dt(thread.get("last_activity"))
            if last is not None and last >= cutoff:
                found.append((last, root_id))
        found.sort(key=lambda item: item[0], reverse=True)
        if limit is not None:
            found = found[: max(0, limit)]
        return [root_id for _last, root_id in found]
