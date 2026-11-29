"""JSON state isolated by team, channel, and thread root id."""

from __future__ import annotations

import fcntl
import json
import os
import threading
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from muse_swarm.guard import parse_dt
from muse_swarm.logging_setup import get_logger
from muse_swarm.secure import secure_write_text

PROCESSED_CAP = 5000
logger = get_logger()
_MISSING = object()


def _now() -> datetime:
    return datetime.now(timezone.utc)


class StateStore:
    def __init__(self, path: Any, *, timeout_seconds: int = 7200) -> None:
        self.path = Path(path)
        self.timeout_seconds = timeout_seconds
        self.data: dict[str, Any] = {}
        self._processed: set[str] = set()
        self._base: dict[str, Any] | None = None
        self._thread_lock = threading.Lock()
        self._lock_path = self.path.with_name(self.path.name + ".lock")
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
        self._reindex()
        version = self.data.get("schema_version") or 1
        try:
            version = int(version)
        except (TypeError, ValueError):
            version = 1
        # Only an existing, successfully parsed file is migrated and written
        # back. A brand-new store stays in memory at schema 2 until something
        # else saves it, so tests that expect no file yet still pass.
        if self.path.is_file() and had_content and version < 2:
            self._base = deepcopy(self.data)
            self._migrate_v2()
        else:
            self.data["schema_version"] = 2
            self._base = deepcopy(self.data)

    def save(self) -> None:
        """Re-read the latest file under a lock, merge this process's edits, then replace."""
        with self._exclusive():
            self._save_locked()

    def _save_locked(self) -> None:
        disk = self._read_disk()
        if self._base is None or disk is None:
            merged = self.data
        else:
            merged = _merge(self._base, self.data, _snapshot(disk))
        secure_write_text(self.path, json.dumps(merged, ensure_ascii=False, indent=2))
        # Keep the caller's nested objects when the disk had nothing new.
        # Replacing the tree here would drop reply counts recorded after this
        # save returns, because handlers still hold the thread dict.
        if merged is not self.data and merged != self.data:
            self.data = merged
        self._reindex()
        self._base = deepcopy(self.data)

    def _read_disk(self) -> dict[str, Any] | None:
        if not self.path.is_file():
            return None
        try:
            raw = self.path.read_text(encoding="utf-8")
        except OSError as exc:
            logger.error("无法读取状态文件 %s：%s", self.path, exc)
            return None
        if not raw.strip():
            return None
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            logger.error("合并时状态文件无法解析，改写本进程内存：%s", exc)
            return None
        if not isinstance(parsed, dict):
            return None
        return parsed

    def _reindex(self) -> None:
        processed = self.data.get("processed")
        if not isinstance(processed, list):
            self.data["processed"] = []
            processed = self.data["processed"]
        self._processed = {
            item["id"] for item in processed if isinstance(item, dict) and item.get("id")
        }

    @contextmanager
    def _exclusive(self) -> Iterator[None]:
        self._thread_lock.acquire()
        fd: int | None = None
        try:
            self._lock_path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(self._lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                os.chmod(self._lock_path, 0o600)
            except OSError:
                pass
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
            self._thread_lock.release()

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
        """Keep the floor at least ``skew_seconds`` behind ``now``.

        A missing floor, or one that sits later than that (a restart that
        would otherwise start from "now"), is pulled backward. An older floor
        is left where it is.
        """
        start = now - timedelta(seconds=max(0, skew_seconds))
        current = parse_dt(self.data.get("ignore_before"))
        if current is None or current > start:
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

    def note_watched_root(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        created: datetime | None,
    ) -> None:
        """Remember a root so later replies can be fetched without a local thread."""
        if not root_id:
            return
        node = self.channel(team_id, channel_id)
        watched = node.get("watched_roots")
        if not isinstance(watched, dict):
            watched = {}
            node["watched_roots"] = watched
        item = watched.get(root_id)
        if not isinstance(item, dict):
            item = {"reply_until": None, "last_reply_id": "", "last_scan": None}
            watched[root_id] = item
        if created is not None and not item.get("created"):
            item["created"] = created.isoformat()

    def prune_watched_roots(self, team_id: str, channel_id: str, cutoff: datetime) -> None:
        node = self.channel(team_id, channel_id)
        watched = node.get("watched_roots")
        if not isinstance(watched, dict):
            return
        for root_id, item in list(watched.items()):
            created = parse_dt(item.get("created")) if isinstance(item, dict) else None
            if created is not None and created < cutoff:
                del watched[root_id]

    def watched_scan_order(self, team_id: str, channel_id: str) -> list[str]:
        node = self.channel(team_id, channel_id)
        watched = node.get("watched_roots") or {}
        if not isinstance(watched, dict):
            return []
        rows: list[tuple[datetime, datetime, str]] = []
        oldest = datetime.min.replace(tzinfo=timezone.utc)
        for root_id, item in watched.items():
            if not isinstance(item, dict):
                item = {}
            last = parse_dt(item.get("last_scan")) or oldest
            created = parse_dt(item.get("created")) or last
            rows.append((last, created, str(root_id)))
        rows.sort()
        return [root_id for _last, _created, root_id in rows]

    def mark_watched_scan(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        now: datetime,
        reply_until: datetime | None,
        last_reply_id: str,
    ) -> None:
        node = self.channel(team_id, channel_id)
        watched = node.get("watched_roots") or {}
        item = watched.get(root_id) if isinstance(watched, dict) else None
        if not isinstance(item, dict):
            return
        item["last_scan"] = now.isoformat()
        if reply_until is not None:
            current = parse_dt(item.get("reply_until"))
            if current is None or reply_until > current:
                item["reply_until"] = reply_until.isoformat()
                item["last_reply_id"] = last_reply_id or item.get("last_reply_id") or ""


def _snapshot(data: dict[str, Any]) -> dict[str, Any]:
    """Fill keys a writer always keeps, without treating that as a user edit."""
    copied = deepcopy(data)
    copied.setdefault("schema_version", 1)
    copied.setdefault("processed", [])
    copied.setdefault("channels", {})
    copied.setdefault("threads", {})
    copied.setdefault("cursors", {})
    copied.setdefault("tasks", {})
    if not isinstance(copied.get("processed"), list):
        copied["processed"] = []
    if not isinstance(copied.get("tasks"), dict):
        copied["tasks"] = {}
    return copied


def _merge(base: Any, mine: Any, theirs: Any) -> Any:
    """Three-way merge. Unchanged keys keep the on-disk value; our edits win ties."""
    if isinstance(mine, dict) and isinstance(theirs, dict) and isinstance(base, dict):
        return _merge_dict(base, mine, theirs)
    if isinstance(mine, list) and isinstance(theirs, list):
        base_list = base if isinstance(base, list) else []
        if mine == base_list:
            return deepcopy(theirs)
        if theirs == base_list:
            return deepcopy(mine)
        return _merge_list(base_list, mine, theirs)
    if mine != base:
        return deepcopy(mine)
    return deepcopy(theirs)


def _merge_dict(base: dict, mine: dict, theirs: dict) -> dict:
    out: dict[str, Any] = {}
    for key in set(base) | set(mine) | set(theirs):
        b = base[key] if key in base else _MISSING
        m = mine[key] if key in mine else _MISSING
        t = theirs[key] if key in theirs else _MISSING
        if m == b:
            if t is not _MISSING:
                out[key] = deepcopy(t)
            continue
        if t == b:
            if m is not _MISSING:
                out[key] = deepcopy(m)
            continue
        merged = _merge_both(b, m, t)
        if merged is not _MISSING:
            out[key] = merged
    return out


def _merge_both(base: Any, mine: Any, theirs: Any) -> Any:
    if mine is _MISSING:
        return deepcopy(theirs) if theirs is not _MISSING else _MISSING
    if theirs is _MISSING:
        return deepcopy(mine)
    if isinstance(mine, dict) and isinstance(theirs, dict):
        base_dict = base if isinstance(base, dict) else {}
        return _merge_dict(base_dict, mine, theirs)
    if isinstance(mine, list) and isinstance(theirs, list):
        base_list = base if isinstance(base, list) else []
        return _merge_list(base_list, mine, theirs)
    return deepcopy(mine)


def _merge_list(base: list, mine: list, theirs: list) -> list:
    if not _id_list(base) or not _id_list(mine) or not _id_list(theirs):
        return deepcopy(mine)
    base_by = _by_id(base)
    mine_by = _by_id(mine)
    theirs_by = _by_id(theirs)
    order: list[str] = []
    for item in list(theirs) + list(mine):
        item_id = str(item.get("id") or "") if isinstance(item, dict) else ""
        if item_id and item_id not in order:
            order.append(item_id)
    merged: list[Any] = []
    for item_id in order:
        b = base_by.get(item_id, _MISSING)
        m = mine_by.get(item_id, _MISSING)
        t = theirs_by.get(item_id, _MISSING)
        if m == b:
            chosen = t
        elif t == b:
            chosen = m
        elif m is _MISSING:
            chosen = t
        elif t is _MISSING:
            chosen = m
        elif isinstance(m, dict) and isinstance(t, dict):
            chosen = _merge_dict(b if isinstance(b, dict) else {}, m, t)
        else:
            chosen = m
        if chosen is not _MISSING:
            merged.append(deepcopy(chosen))
    return merged


def _id_list(items: list) -> bool:
    if not items:
        return True
    return all(isinstance(item, dict) and item.get("id") for item in items)


def _by_id(items: list) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for item in items:
        if isinstance(item, dict) and item.get("id"):
            found[str(item["id"])] = item
    return found
