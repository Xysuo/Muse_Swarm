"""Per-channel inbox of events a Muse must handle.

The daemon writes these files. It does not generate task text and it does not
call a model. An optional wake command is spawned with the event path appended;
the command itself is not logged.
"""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from muse_swarm.guard import parse_dt
from muse_swarm.logging_setup import get_logger
from muse_swarm.secure import secure_write_text

logger = get_logger()

_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


def inbox_dir_for(state_path: Path) -> Path:
    """var/state/state.json -> var/inbox; a flat state file sits next to inbox/."""
    parent = state_path.parent
    if parent.name == "state":
        return parent.parent / "inbox"
    return parent / "inbox"


def _seg(value: str) -> str:
    cleaned = _SAFE.sub("_", value or "none").strip("._")
    return (cleaned or "none")[:80]


class Inbox:
    def __init__(self, root: Path, wake: str = "") -> None:
        self.root = root
        self.wake = wake or ""

    def write(self, event: dict[str, Any]) -> bool:
        """Write one event. Return False when this id was already stored."""
        event_id = str(event.get("id") or "")
        if not event_id:
            return False
        team = str(event.get("team_id") or "none")
        channel = str(event.get("channel_id") or "none")
        task = str(event.get("task_id") or "_channel")
        path = self.root / _seg(team) / _seg(channel) / _seg(task) / f"{_seg(event_id)}.json"
        if path.is_file():
            return False
        payload = dict(event)
        payload.setdefault("acked", False)
        secure_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))
        self._wake(path)
        return True

    def list_events(
        self,
        *,
        team_id: str = "",
        channel_id: str = "",
        include_acked: bool = False,
    ) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        found: list[dict[str, Any]] = []
        for path in sorted(self.root.rglob("*.json")):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(item, dict):
                continue
            if not include_acked and item.get("acked"):
                continue
            if team_id and item.get("team_id") != team_id:
                continue
            if channel_id and item.get("channel_id") != channel_id:
                continue
            found.append(item)
        return found

    def ack(self, event_id: str) -> bool:
        if not event_id or not self.root.is_dir():
            return False
        for path in self.root.rglob("*.json"):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(item, dict) or item.get("id") != event_id:
                continue
            item["acked"] = True
            secure_write_text(path, json.dumps(item, ensure_ascii=False, indent=2))
            return True
        return False

    def _wake(self, path: Path) -> None:
        if not self.wake.strip():
            return
        try:
            argv = shlex.split(self.wake) + [str(path)]
        except ValueError:
            logger.warning("唤醒命令无法解析，已跳过")
            return
        try:
            subprocess.run(argv, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            logger.warning("唤醒命令没有成功，轮询继续")


def sweep_timeouts(state: Any, settings: Any, now: datetime) -> int:
    """Record one inbox timeout per overdue subtask or task. Do not send text.

    A state flag stops a restart from writing the same reminder again.
    """
    inbox = Inbox(settings.inbox_dir, getattr(settings, "wake_command", "") or "")
    guard = settings.guard
    sub_limit = int(getattr(guard, "subtask_timeout_seconds", 0) or 0)
    task_limit = int(getattr(guard, "task_timeout_seconds", 0) or 0)
    ack_limit = int(getattr(guard, "ack_timeout_seconds", 0) or 0)
    wrote = 0
    changed = False
    for team_id, channel_id, task in state.iter_tasks():
        if task.get("status") != "open":
            continue
        created = parse_dt(task.get("created_at"))
        if (
            task_limit > 0
            and created is not None
            and not task.get("timeout_notified")
            and (now - created).total_seconds() >= task_limit
        ):
            event_id = f"timeout:{task.get('id')}:task"
            inbox.write(
                {
                    "id": event_id,
                    "kind": "timeout",
                    "team_id": team_id,
                    "channel_id": channel_id,
                    "task_id": task.get("id") or "",
                    "thread_id": task.get("root_id") or task.get("id") or "",
                    "text": "任务已超过总时限",
                    "created_at": now.isoformat(),
                }
            )
            task["timeout_notified"] = True
            changed = True
            wrote += 1
        for sub in task.get("subtasks") or []:
            if not isinstance(sub, dict):
                continue
            status = sub.get("status")
            if status == "blocked" and not sub.get("blocked_notified"):
                inbox.write(
                    {
                        "id": f"blocked:{task.get('id')}:{sub.get('id')}",
                        "kind": "blocked",
                        "team_id": team_id,
                        "channel_id": channel_id,
                        "task_id": task.get("id") or "",
                        "thread_id": task.get("root_id") or task.get("id") or "",
                        "subtask_id": sub.get("id") or "",
                        "text": "子任务卡住了：" + str(sub.get("blocked_reason") or "需要处理"),
                        "created_at": now.isoformat(),
                    }
                )
                sub["blocked_notified"] = True
                changed = True
                wrote += 1
            assigned = parse_dt(sub.get("assigned_at"))
            age = None if assigned is None else (now - assigned).total_seconds()
            active = status in {"assigned", "acked", "in_progress", "blocked"}
            if (
                active
                and sub_limit > 0
                and age is not None
                and age >= sub_limit
                and not sub.get("timeout_notified")
            ):
                inbox.write(
                    {
                        "id": f"timeout:{task.get('id')}:{sub.get('id')}",
                        "kind": "timeout",
                        "team_id": team_id,
                        "channel_id": channel_id,
                        "task_id": task.get("id") or "",
                        "thread_id": task.get("root_id") or task.get("id") or "",
                        "subtask_id": sub.get("id") or "",
                        "text": "子任务已超时",
                        "created_at": now.isoformat(),
                    }
                )
                sub["timeout_notified"] = True
                sub["ack_timeout_notified"] = True
                changed = True
                wrote += 1
                continue
            if (
                status == "assigned"
                and not sub.get("acked_at")
                and ack_limit > 0
                and age is not None
                and age >= ack_limit
                and not sub.get("ack_timeout_notified")
            ):
                inbox.write(
                    {
                        "id": f"ack-timeout:{task.get('id')}:{sub.get('id')}",
                        "kind": "ack_timeout",
                        "team_id": team_id,
                        "channel_id": channel_id,
                        "task_id": task.get("id") or "",
                        "thread_id": task.get("root_id") or task.get("id") or "",
                        "subtask_id": sub.get("id") or "",
                        "text": "子任务已派出，还没有确认接到",
                        "created_at": now.isoformat(),
                    }
                )
                sub["ack_timeout_notified"] = True
                changed = True
                wrote += 1
    if changed:
        state.save()
    return wrote
