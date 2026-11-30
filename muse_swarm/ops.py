"""Task and send operations the Muse on this VM calls.

The daemon checks role, dependency, load, and thread guards. It does not invent
task prose and it does not call a model. Titles, reports, and summaries are
arguments supplied by the Muse.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from muse_swarm import texts
from muse_swarm.config import GuardSettings, Settings
from muse_swarm.graph import ClientError
from muse_swarm.guard import (
    channel_over_limit,
    evaluate,
    lock_thread,
    parse_dt,
    pingpong_over_limit,
    record_notice,
    record_reply,
)
from muse_swarm.inbox import Inbox, inbox_dir_for
from muse_swarm.mentions import build_mention_message
from muse_swarm.protocol import protocol_footer
from muse_swarm.roster import is_review_role, normalize_role
from muse_swarm.state import StateStore


class OpsError(Exception):
    """A role, guard, or usage check failed. Safe to show to the Muse."""


@dataclass
class Runtime:
    settings: Settings
    state: StateStore
    graph: Any
    self_id: str
    now: datetime | None = None

    def clock(self) -> datetime:
        return self.now or datetime.now(timezone.utc)

    def inbox(self) -> Inbox:
        root = self.settings.inbox_dir if self.settings.data_dir else inbox_dir_for(self.state.path)
        if self.state.path.parent.name != "state":
            root = inbox_dir_for(self.state.path)
        return Inbox(root, self.settings.wake_command)


def choose_delivery(mode: str, thread: dict[str, Any] | None, limits: GuardSettings) -> str:
    """Choose how a Muse-authored message is posted.

    Same-task dispatch, report, handoff, and summary stay replies in the task
    thread (POST .../messages/{root}/replies). A new topic, a task that must be
    tracked on its own, or a thread that is closed or already at the reply
    round cap uses a new channel message
    (POST /teams/{team}/channels/{channel}/messages) that cites the source
    thread id. Both calls use the existing ChannelMessage.Send permission;
    this daemon does not request a new scope.

    ``--reply`` on a closed or too-long thread is rejected. The Muse must send
    with ``--new`` and cite the source thread.
    """
    if mode == "new":
        return "new"
    if mode != "reply":
        raise OpsError("发送方式只能是 --reply 或 --new")
    thread = thread or {}
    if thread.get("locked"):
        raise OpsError("线程已关闭，请改用 send --new，并写上来源线程")
    if int(thread.get("reply_count") or 0) >= limits.max_replies_per_thread:
        raise OpsError("线程过长，请改用 send --new，并写上来源线程")
    return "reply"


def resolve_channel(
    settings: Settings,
    team_id: str,
    channel_id: str,
    *,
    state: Any = None,
    task_id: str = "",
) -> tuple[str, str]:
    if team_id and channel_id:
        return team_id, channel_id
    if len(settings.channels) == 1:
        channel = settings.channels[0]
        return channel.team_id, channel.channel_id
    # Multiple channels: if the task id lives in exactly one, use that.
    if state is not None and task_id:
        hits = [
            (team, channel)
            for team, channel, task in state.iter_tasks()
            if str(task.get("id") or "") == task_id
        ]
        unique = {(team, channel) for team, channel in hits}
        if len(unique) == 1:
            return hits[0]
    raise OpsError("有多个频道，请指定 --team 和 --channel")


def parse_sub_spec(raw: str) -> dict[str, Any]:
    parts = [part.strip() for part in raw.split("|")]
    if len(parts) < 2 or not parts[0] or not parts[1]:
        raise OpsError("子任务格式：标题|role|依赖标题,依赖标题")
    deps: list[str] = []
    if len(parts) >= 3 and parts[2]:
        deps = [item.strip() for item in parts[2].split(",") if item.strip()]
    return {"title": parts[0], "role": normalize_role(parts[1]), "depends_on": deps}


def task_show(rt: Runtime, team_id: str, channel_id: str, task_id: str = "") -> list[dict[str, Any]]:
    if task_id:
        task = rt.state.get_task(team_id, channel_id, task_id)
        if task is None:
            raise OpsError("没有这个任务")
        return [task]
    return [task for team, channel, task in rt.state.iter_tasks() if team == team_id and channel == channel_id]


def task_split(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    items: list[dict[str, Any]],
) -> dict[str, Any]:
    _require_leader(rt, team_id, channel_id)
    if not items:
        raise OpsError("请至少给出一个子任务")
    existing = rt.state.get_task(team_id, channel_id, task_id)
    if existing and existing.get("subtasks"):
        raise OpsError("任务已拆分，不会重复创建")
    if existing and existing.get("status") == "closed":
        raise OpsError("任务已关闭")
    now = rt.clock()
    thread = _thread_view(rt, team_id, channel_id, task_id)
    subs: list[dict[str, Any]] = []
    titles: dict[str, str] = {}
    for index, item in enumerate(items, start=1):
        title = str(item.get("title") or "").strip()
        role = normalize_role(str(item.get("role") or ""))
        if not title or not role:
            raise OpsError("每个子任务都要有标题和 role")
        if title in titles:
            raise OpsError(f"子任务标题重复：{title}")
        sub_id = f"s{index}"
        titles[title] = sub_id
        subs.append(
            {
                "id": sub_id,
                "title": title,
                "role": role,
                "depends_on": list(item.get("depends_on") or []),
                "status": "pending",
                "assignee_id": "",
                "assigned_at": None,
                "timeout_notified": False,
                "report": "",
                "refuse_reason": "",
                "reviews": [],
            }
        )
    known = {sub["id"] for sub in subs}
    for sub in subs:
        resolved: list[str] = []
        for dep in sub["depends_on"]:
            target = titles.get(dep, dep)
            if target == sub["id"] or target not in known:
                raise OpsError(f"找不到依赖：{dep}")
            resolved.append(target)
        sub["depends_on"] = resolved
    task = {
        "id": task_id,
        "root_id": task_id,
        "leader_id": rt.self_id,
        "requester_id": _human_requester(thread, rt.self_id),
        "requester_name": _human_requester_name(thread, rt.self_id),
        "status": "open",
        "created_at": now.isoformat(),
        "timeout_notified": False,
        "delivered": False,
        "subtasks": subs,
    }
    rt.state.put_task(team_id, channel_id, task)
    rt.state.save()
    return task


def task_assign(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    to: str,
) -> dict[str, Any]:
    _require_leader(rt, team_id, channel_id)
    task = _open_task(rt, team_id, channel_id, task_id)
    sub = _subtask(task, sub_id)
    if sub["status"] == "done":
        raise OpsError("子任务已完成")
    done = {item["id"] for item in task["subtasks"] if item.get("status") == "done"}
    missing = [dep for dep in sub.get("depends_on") or [] if dep not in done]
    if missing:
        raise OpsError("上游子任务还没完成，不能派发")
    target_id = _resolve_target(rt, team_id, channel_id, sub["role"], to)
    if sub.get("status") == "assigned" and sub.get("assignee_id") == target_id:
        raise OpsError("已经派给该 Muse，不会重复 @")
    person = _person(rt, team_id, channel_id, target_id)
    if person.get("role") != sub["role"]:
        raise OpsError(f"只能派给 role={sub['role']} 的 Muse")
    now = rt.clock()
    footer = protocol_footer(
        kind="assign",
        task=task_id,
        sub=sub_id,
        role=sub["role"],
        leader=rt.self_id,
        to=target_id,
    )
    text = f"{sub['title']}\n{footer}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        task["root_id"],
        text,
        [_public_person(person)],
        now,
        kind="assign",
    )
    sub["status"] = "assigned"
    sub["assignee_id"] = target_id
    sub["assigned_at"] = now.isoformat()
    sub["acked_at"] = None
    sub["last_progress"] = ""
    sub["last_progress_at"] = None
    sub["blocked_reason"] = ""
    sub["blocked_need"] = ""
    sub["timeout_notified"] = False
    sub["ack_timeout_notified"] = False
    sub["blocked_notified"] = False
    sub["refuse_reason"] = ""
    rt.state.put_task(team_id, channel_id, task)
    rt.state.save()
    return sub


_ACTIVE = {"assigned", "acked", "in_progress", "blocked"}


def task_ack(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    text: str = "",
) -> None:
    """One in-thread acceptance. Does not @ the leader and does not count ping-pong."""
    task, sub = _own_subtask(rt, team_id, channel_id, task_id, sub_id)
    if sub.get("status") != "assigned":
        raise OpsError("只有刚派来、还没确认的子任务需要 task ack")
    now = rt.clock()
    words = text.strip() or "我接了，开始做。"
    body = f"{words}\n{protocol_footer(kind='ack', task=task_id, sub=sub_id)}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        task.get("root_id") or task_id,
        body,
        [],
        now,
        kind="ack",
        count_pingpong=False,
        allow_overflow=False,
    )
    sub = _refresh_sub(rt, team_id, channel_id, task_id, sub_id)
    sub["status"] = "acked"
    sub["acked_at"] = now.isoformat()
    rt.state.put_task(team_id, channel_id, rt.state.get_task(team_id, channel_id, task_id))
    rt.state.save()


def task_progress(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    text: str,
) -> None:
    task, sub = _own_subtask(rt, team_id, channel_id, task_id, sub_id)
    if sub.get("status") not in {"acked", "in_progress", "blocked"}:
        raise OpsError("先 task ack 确认接到，再报进度")
    if not text.strip():
        raise OpsError("请写上进度")
    now = rt.clock()
    body = f"{text.strip()}\n{protocol_footer(kind='progress', task=task_id, sub=sub_id)}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        task.get("root_id") or task_id,
        body,
        [],
        now,
        kind="progress",
        count_pingpong=False,
        allow_overflow=False,
    )
    sub = _refresh_sub(rt, team_id, channel_id, task_id, sub_id)
    sub["status"] = "in_progress"
    sub["last_progress"] = text.strip()
    sub["last_progress_at"] = now.isoformat()
    sub["blocked_reason"] = ""
    sub["blocked_need"] = ""
    rt.state.put_task(team_id, channel_id, rt.state.get_task(team_id, channel_id, task_id))
    rt.state.save()


def task_blocked(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    reason: str,
    need: str,
    people: list[dict[str, Any]] | None = None,
    *,
    as_new: bool = False,
) -> None:
    task, sub = _own_subtask(rt, team_id, channel_id, task_id, sub_id)
    if sub.get("status") not in _ACTIVE:
        raise OpsError("这个子任务现在不能标成阻塞")
    if not reason.strip() or not need.strip():
        raise OpsError("请写上卡在哪里、需要什么")
    leader = _leader_person(rt, team_id, channel_id)
    targets = [_public_person(leader)]
    for person in people or []:
        if str(person.get("id") or "") and str(person.get("id")) != str(leader.get("id")):
            targets.append(person)
    now = rt.clock()
    body = f"{reason.strip()}\n需要：{need.strip()}\n{protocol_footer(kind='blocked', task=task_id, sub=sub_id)}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        task.get("root_id") or task_id,
        body,
        targets,
        now,
        kind="blocked",
        as_new=as_new,
    )
    sub = _refresh_sub(rt, team_id, channel_id, task_id, sub_id)
    sub["status"] = "blocked"
    sub["blocked_reason"] = reason.strip()
    sub["blocked_need"] = need.strip()
    sub["blocked_notified"] = False
    rt.state.put_task(team_id, channel_id, rt.state.get_task(team_id, channel_id, task_id))
    rt.state.save()


def task_request(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    person: dict[str, Any],
    text: str,
) -> None:
    """Ask another member directly. Opens a new channel message and does not change status."""
    task, _sub = _own_subtask(rt, team_id, channel_id, task_id, sub_id)
    if not text.strip():
        raise OpsError("请写上要对方做什么")
    if not str(person.get("id") or "").strip():
        raise OpsError("请用 --to id:名字 指定同事")
    now = rt.clock()
    body = f"{text.strip()}\n{protocol_footer(kind='request', task=task_id, sub=sub_id)}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        task.get("root_id") or task_id,
        body,
        [person],
        now,
        kind="request",
        as_new=True,
    )


def task_report(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    text: str,
    *,
    as_new: bool = False,
) -> None:
    task, sub = _own_subtask(rt, team_id, channel_id, task_id, sub_id)
    if sub.get("status") not in _ACTIVE:
        raise OpsError("只能回报派给自己、且尚未完成的子任务")
    if not text.strip():
        raise OpsError("请写上回报内容")
    leader = _leader_person(rt, team_id, channel_id)
    now = rt.clock()
    body = f"{text.strip()}\n{protocol_footer(kind='report', task=task_id, sub=sub_id)}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        task.get("root_id") or task_id,
        body,
        [_public_person(leader)],
        now,
        kind="report",
        as_new=as_new,
    )
    sub = _refresh_sub(rt, team_id, channel_id, task_id, sub_id)
    sub["status"] = "done"
    sub["report"] = text.strip()
    rt.state.put_task(team_id, channel_id, rt.state.get_task(team_id, channel_id, task_id))
    rt.state.save()


def task_refuse(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    reason: str,
) -> None:
    role = _require_role(rt, team_id, channel_id)
    task = _open_task(rt, team_id, channel_id, task_id)
    sub = _subtask(task, sub_id)
    if sub.get("role") and sub.get("role") != role:
        raise OpsError("这个子任务不是你的 role")
    if sub.get("assignee_id") != rt.self_id or sub.get("status") not in _ACTIVE:
        raise OpsError("只能拒绝派给自己、且尚未完成的子任务")
    if not reason.strip():
        raise OpsError("拒绝时要说明理由")
    leader = _leader_person(rt, team_id, channel_id)
    now = rt.clock()
    body = f"{reason.strip()}\n{protocol_footer(kind='refuse', task=task_id, sub=sub_id)}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        task.get("root_id") or task_id,
        body,
        [_public_person(leader)],
        now,
        kind="refuse",
    )
    sub["status"] = "refused"
    sub["refuse_reason"] = reason.strip()
    rt.state.put_task(team_id, channel_id, task)
    rt.state.save()


def task_review(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
    text: str,
) -> None:
    role = _require_role(rt, team_id, channel_id)
    if not is_review_role(role):
        raise OpsError("只有 reviewer 或 supervisor 可以向组长提交审核")
    if not text.strip():
        raise OpsError("请写上审核意见")
    leader = _leader_person(rt, team_id, channel_id)
    task = rt.state.get_task(team_id, channel_id, task_id)
    root_id = (task or {}).get("root_id") or task_id
    if task and task.get("status") == "closed":
        raise OpsError("任务已关闭")
    now = rt.clock()
    body = f"{text.strip()}\n{protocol_footer(kind='review', task=task_id, sub=sub_id)}"
    _post_task_message(
        rt,
        team_id,
        channel_id,
        root_id,
        body,
        [_public_person(leader)],
        now,
        kind="review",
    )


def task_deliver(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    text: str,
    *,
    as_new: bool = False,
) -> None:
    _require_leader(rt, team_id, channel_id)
    task = _open_task(rt, team_id, channel_id, task_id)
    if not text.strip():
        raise OpsError("请写上交给人类的摘要")
    now = rt.clock()
    if not _ready_to_deliver(task, now, rt.settings.guard):
        raise OpsError("还有子任务未完成，不能向人类交付")
    requester = task.get("requester_id") or ""
    if not requester:
        raise OpsError("还不知道下单人，不能交付")
    person = {
        "id": requester,
        "displayName": task.get("requester_name") or requester,
        "userIdentityType": "aadUser",
    }
    root_id = task.get("root_id") or task_id
    thread = rt.state.thread(team_id, channel_id, root_id, now)
    if thread.get("locked"):
        raise OpsError("线程已关闭，不能交付")
    _ensure_channel_room(rt, team_id, channel_id, now)
    if as_new:
        _graph_new(rt, team_id, channel_id, text.strip(), [person], f"来源线程 {root_id}")
        _mark_channel(rt, team_id, channel_id, now)
        fresh = rt.state.thread(team_id, channel_id, root_id, now)
        if not fresh.get("locked") and int(fresh.get("reply_count") or 0) < rt.settings.guard.max_replies_per_thread:
            _graph_reply(rt, team_id, channel_id, root_id, "结果已另发一条频道消息。", [])
            record_reply(fresh, "channel", now, count_pingpong=False, kind="reply")
            _mark_channel(rt, team_id, channel_id, now)
    else:
        _post_task_message(rt, team_id, channel_id, root_id, text.strip(), [person], now, kind="deliver")
    stored = rt.state.get_task(team_id, channel_id, task_id)
    if stored is None:
        raise OpsError("没有这个任务")
    stored["delivered"] = True
    rt.state.put_task(team_id, channel_id, stored)
    rt.state.save()


def task_close(rt: Runtime, team_id: str, channel_id: str, task_id: str) -> None:
    _require_leader(rt, team_id, channel_id)
    task = rt.state.get_task(team_id, channel_id, task_id)
    if task is None:
        raise OpsError("没有这个任务")
    if task.get("status") == "closed":
        raise OpsError("任务已关闭")
    now = rt.clock()
    task["status"] = "closed"
    task["closed_at"] = now.isoformat()
    root_id = task.get("root_id") or task_id
    thread = rt.state.thread(team_id, channel_id, root_id, now)
    lock_thread(thread, now)
    rt.state.put_task(team_id, channel_id, task)
    rt.state.save()


def send(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    text: str,
    people: list[dict[str, Any]],
    mode: str,
    root_id: str = "",
    source: str = "",
) -> str:
    """Send Muse-authored text. Reject @ of a human requester from this path.

    Only ``task deliver`` may mention the human who opened the task.
    """
    if not text.strip():
        raise OpsError("请写上要发送的内容")
    _reject_human_targets(rt, team_id, channel_id, people)
    now = rt.clock()
    _ensure_channel_room(rt, team_id, channel_id, now)
    mentioned = bool(people)
    if mode == "reply":
        if not root_id:
            raise OpsError("回复需要 --reply 根消息 id")
        if _task_closed(rt, team_id, channel_id, root_id):
            raise OpsError("任务已关闭，这条线程不再回复。请用 send --new 另起一条，并写上来源线程")
        thread = rt.state.thread(team_id, channel_id, root_id, now)
        choose_delivery("reply", thread, rt.settings.guard)
        peer = str(people[0]["id"]) if people else "channel"
        decision = evaluate(thread, peer, now, rt.settings.guard, kind="reply", count_pingpong=mentioned)
        if not decision.allow:
            if decision.send_notice:
                _send_notice(rt, team_id, channel_id, root_id, thread, decision.reason)
            raise OpsError("已达到回复上限，请改用 send --new，并写上来源线程")
        _graph_reply(rt, team_id, channel_id, root_id, text.strip(), people)
        record_reply(thread, peer, now, count_pingpong=mentioned, kind="reply")
        _mark_channel(rt, team_id, channel_id, now)
        rt.state.save()
        return "reply"
    choose_delivery("new", None, rt.settings.guard)
    if mentioned and root_id and pingpong_over_limit(rt.state.thread(team_id, channel_id, root_id, now), str(people[0]["id"]), "reply", now, rt.settings.guard):
        raise OpsError("这类消息太密，请过一会儿再发")
    suffix = f"来源线程 {source}" if source else ""
    _graph_new(rt, team_id, channel_id, text.strip(), people, suffix)
    if mentioned and root_id:
        record_reply(
            rt.state.thread(team_id, channel_id, root_id, now),
            str(people[0]["id"]),
            now,
            count_pingpong=True,
            kind="reply",
            count_thread=False,
        )
    _mark_channel(rt, team_id, channel_id, now)
    rt.state.save()
    return "new"



def format_standup(rt: Runtime, team_id: str, channel_id: str) -> str:
    """Readable team board: who has what role, and open task status."""
    roster = rt.state.roster_of(team_id, channel_id)
    lines = ["【团队状态】"]
    if not roster:
        lines.append("名册空。")
    else:
        lines.append("成员：")
        for person in roster:
            name = person.get("displayName") or person.get("id") or "?"
            role = person.get("role") or "-"
            spec = person.get("specialty") or ""
            extra = f"，专长 {spec}" if spec else ""
            lines.append(f"- {name}（{role}{extra}）")
    tasks = [
        task for team, channel, task in rt.state.iter_tasks()
        if team == team_id and channel == channel_id and task.get("status") != "closed"
    ]
    if not tasks:
        lines.append("当前没有进行中的任务。")
    else:
        lines.append("进行中：")
        for task in tasks[:5]:
            tid = str(task.get("id") or "")[:8]
            title = str(task.get("title") or tid)
            lines.append(f"- {title}")
            for sub in task.get("subtasks") or []:
                status = sub.get("status") or "?"
                who = sub.get("assignee_name") or sub.get("assignee_id") or "未分配"
                lines.append(f"  · {sub.get('title') or sub.get('id')} → {who} [{status}]")
    lines.append("需要帮忙的直接 @ 对应角色。")
    return "\n".join(lines)


def format_roster(rt: Runtime, team_id: str, channel_id: str) -> list[dict[str, Any]]:
    return rt.state.roster_of(team_id, channel_id)


def role_assign(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    who: str,
    role: str,
    specialty: str = "",
) -> dict[str, Any]:
    """Leader posts a structured @ that sets one member's official role.

    The leader Muse chooses the role. This function only checks that the caller
    is the leader and refuses to hand out leader itself.
    """
    _require_leader(rt, team_id, channel_id)
    open_tasks = [
        task for team, channel, task in rt.state.iter_tasks()
        if team == team_id and channel == channel_id and task.get("status") == "open"
    ]
    if not open_tasks:
        raise OpsError("这个频道还没有进行中的任务，不要从别的频道搬角色过来。先等本频道有任务再分配")
    official = normalize_role(role)
    if not official:
        raise OpsError("请指定 role")
    if official == "leader":
        raise OpsError("组长只能由真人指定，不能分配 leader")
    person = _resolve_person(rt, team_id, channel_id, who)
    footer = protocol_footer(kind="role", user=str(person.get("id") or ""), role=official, leader=rt.self_id)
    text = f"分配角色 {official}"
    if specialty.strip():
        text += f"。专长：{specialty.strip()}"
    text = f"{text}\n{footer}"
    _graph_new(rt, team_id, channel_id, text, [_public_person(person)], "")
    rt.state.upsert_roster(
        team_id,
        channel_id,
        str(person.get("id") or ""),
        str(person.get("displayName") or person.get("id") or ""),
        official,
        specialty.strip(),
    )
    rt.state.save()
    return {"id": person.get("id"), "role": official, "specialty": specialty.strip()}


def _require_role(rt: Runtime, team_id: str, channel_id: str) -> str:
    role = rt.state.role_of(team_id, channel_id)
    if not role:
        raise OpsError("本机还没有在这个频道认领 role")
    return role



def _human_requester(thread: dict[str, Any], leader_id: str) -> str:
    """Return the human orderer. A leader is never the orderer."""
    rid = str(thread.get("requester_id") or "")
    if not rid or rid == leader_id:
        return ""
    return rid


def _human_requester_name(thread: dict[str, Any], leader_id: str) -> str:
    if not _human_requester(thread, leader_id):
        return ""
    return str(thread.get("requester_name") or "")


def _require_leader(rt: Runtime, team_id: str, channel_id: str) -> None:
    if _require_role(rt, team_id, channel_id) != "leader":
        raise OpsError("只有组长可以做这一步")


def _open_task(rt: Runtime, team_id: str, channel_id: str, task_id: str) -> dict[str, Any]:
    task = rt.state.get_task(team_id, channel_id, task_id)
    if task is None:
        raise OpsError("没有这个任务")
    if task.get("status") == "closed":
        raise OpsError("任务已关闭，不会再回复这条线程。新的委托请另起一条消息")
    return task


def _subtask(task: dict[str, Any], sub_id: str) -> dict[str, Any]:
    for sub in task.get("subtasks") or []:
        if sub.get("id") == sub_id:
            return sub
    raise OpsError("没有这个子任务")


def _thread_view(rt: Runtime, team_id: str, channel_id: str, root_id: str) -> dict[str, Any]:
    channel = ((rt.state.data.get("threads") or {}).get(team_id) or {}).get(channel_id) or {}
    node = channel.get(root_id) if isinstance(channel, dict) else None
    return node if isinstance(node, dict) else {}


def _task_closed(rt: Runtime, team_id: str, channel_id: str, root_id: str) -> bool:
    task = rt.state.task_on_root(team_id, channel_id, root_id)
    return bool(task and task.get("status") == "closed")


def _leader_person(rt: Runtime, team_id: str, channel_id: str) -> dict[str, Any]:
    found = [person for person in rt.state.roster_of(team_id, channel_id) if person.get("role") == "leader"]
    found.sort(key=lambda person: str(person.get("id") or ""))
    if not found:
        raise OpsError("名册里还没有组长。请先确认已经看到组长的认领消息")
    return found[0]


def _person(rt: Runtime, team_id: str, channel_id: str, user_id: str) -> dict[str, Any]:
    for person in rt.state.roster_of(team_id, channel_id):
        if person.get("id") == user_id:
            return person
    raise OpsError("名册里没有这个 Muse")


def _resolve_person(rt: Runtime, team_id: str, channel_id: str, who: str) -> dict[str, Any]:
    token = (who or "").strip()
    if not token:
        raise OpsError("请指定用户 id 或显示名")
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    members = rt.state.channel(team_id, channel_id).get("members") or []
    for person in list(rt.state.roster_of(team_id, channel_id)) + list(members):
        if not isinstance(person, dict):
            continue
        user_id = str(person.get("id") or "")
        if not user_id or user_id in seen:
            continue
        if user_id == token or str(person.get("displayName") or "") == token:
            seen.add(user_id)
            found.append(person)
    if len(found) > 1:
        raise OpsError("显示名对应了多个用户，请改用用户 id")
    if len(found) == 1:
        return found[0]
    if any(char.isspace() for char in token):
        raise OpsError("名册里没有这个用户")
    return {"id": token, "displayName": token}


def _public_person(person: dict[str, Any]) -> dict[str, str]:
    user_id = str(person.get("id") or "")
    return {
        "id": user_id,
        "displayName": str(person.get("displayName") or user_id),
        "userIdentityType": "aadUser",
    }


def _resolve_target(rt: Runtime, team_id: str, channel_id: str, role: str, to: str) -> str:
    if to and to != "auto":
        return to
    candidates = [
        person
        for person in rt.state.roster_of(team_id, channel_id)
        if person.get("role") == role and person.get("id") and person.get("id") != rt.self_id
    ]
    if not candidates:
        raise OpsError(f"没有认领 role={role} 的 Muse")
    candidates.sort(key=lambda person: (_load(rt, team_id, channel_id, str(person.get("id"))), str(person.get("id"))))
    return str(candidates[0]["id"])


def _load(rt: Runtime, team_id: str, channel_id: str, user_id: str) -> int:
    count = 0
    for team, channel, task in rt.state.iter_tasks():
        if team != team_id or channel != channel_id or task.get("status") != "open":
            continue
        for sub in task.get("subtasks") or []:
            if sub.get("assignee_id") == user_id and sub.get("status") == "assigned":
                count += 1
    return count


def _ready_to_deliver(task: dict[str, Any], now: datetime, guard: GuardSettings) -> bool:
    pending = [
        sub
        for sub in task.get("subtasks") or []
        if sub.get("status") in {"pending", "assigned"}
    ]
    if not pending:
        return True
    created = task.get("created_at")
    from muse_swarm.guard import parse_dt

    started = parse_dt(created)
    limit = int(getattr(guard, "task_timeout_seconds", 0) or 0)
    if started is not None and limit > 0 and (now - started).total_seconds() >= limit:
        return True
    return False


def _requester_ids(rt: Runtime, team_id: str, channel_id: str) -> set[str]:
    found: set[str] = set()
    for team, channel, task in rt.state.iter_tasks():
        if team == team_id and channel == channel_id and task.get("requester_id"):
            found.add(str(task["requester_id"]))
    threads = ((rt.state.data.get("threads") or {}).get(team_id) or {}).get(channel_id) or {}
    if isinstance(threads, dict):
        for thread in threads.values():
            if isinstance(thread, dict) and thread.get("requester_id"):
                found.add(str(thread["requester_id"]))
    return found


def _reject_human_targets(rt: Runtime, team_id: str, channel_id: str, people: list[dict[str, Any]]) -> None:
    targets = {str(person.get("id") or "") for person in people}
    overlap = targets & _requester_ids(rt, team_id, channel_id)
    if overlap:
        raise OpsError("只有组长的 task deliver 可以 @ 下单人")


def _own_subtask(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    task_id: str,
    sub_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    role = _require_role(rt, team_id, channel_id)
    task = _open_task(rt, team_id, channel_id, task_id)
    sub = _subtask(task, sub_id)
    if sub.get("role") and sub.get("role") != role and role != "leader":
        raise OpsError("这个子任务不是你的 role")
    if sub.get("assignee_id") != rt.self_id:
        raise OpsError("这不是派给你的子任务")
    return task, sub


def _refresh_sub(rt: Runtime, team_id: str, channel_id: str, task_id: str, sub_id: str) -> dict[str, Any]:
    task = rt.state.get_task(team_id, channel_id, task_id)
    if task is None:
        raise OpsError("没有这个任务")
    return _subtask(task, sub_id)


def _ensure_channel_room(rt: Runtime, team_id: str, channel_id: str, now: datetime) -> None:
    node = rt.state.channel(team_id, channel_id)
    stamps = node.get("outbound") if isinstance(node.get("outbound"), list) else []
    if channel_over_limit(stamps, now, rt.settings.guard):
        raise OpsError("这个频道里消息太密，请过一会儿再发")


def _mark_channel(rt: Runtime, team_id: str, channel_id: str, now: datetime) -> None:
    node = rt.state.channel(team_id, channel_id)
    stamps = node.get("outbound")
    if not isinstance(stamps, list):
        stamps = []
        node["outbound"] = stamps
    stamps.append(now.isoformat())
    window = int(getattr(rt.settings.guard, "pingpong_window_seconds", 0) or 0)
    if window > 0 and len(stamps) > 80:
        kept = []
        for item in stamps:
            when = parse_dt(item if isinstance(item, str) else None)
            if when is not None and (now - when).total_seconds() <= window:
                kept.append(item)
        node["outbound"] = kept


def _post_task_message(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    root_id: str,
    text: str,
    people: list[dict[str, Any]],
    now: datetime,
    *,
    kind: str = "reply",
    count_pingpong: bool = True,
    as_new: bool = False,
    allow_overflow: bool = True,
) -> str:
    if _task_closed(rt, team_id, channel_id, root_id):
        raise OpsError("任务已关闭，不会再回复这条线程")
    thread = rt.state.thread(team_id, channel_id, root_id, now)
    if thread.get("locked"):
        raise OpsError("线程已关闭，不会再回复这条线程")
    limits = rt.settings.guard
    peer = str(people[0]["id"]) if people else "channel"
    track_pair = count_pingpong and bool(people)
    _ensure_channel_room(rt, team_id, channel_id, now)
    full = int(thread.get("reply_count") or 0) >= limits.max_replies_per_thread
    if as_new or (full and allow_overflow):
        if track_pair and pingpong_over_limit(thread, peer, kind, now, limits):
            raise OpsError("这类消息太密，请过一会儿再发")
        _graph_new(rt, team_id, channel_id, text, people, f"来源线程 {root_id}")
        if track_pair:
            record_reply(thread, peer, now, count_pingpong=True, kind=kind, count_thread=False)
        _mark_channel(rt, team_id, channel_id, now)
        rt.state.save()
        return "new"
    if full:
        raise OpsError("已达到回复上限，请改用新开一条频道消息，并写上来源线程")
    decision = evaluate(thread, peer, now, limits, kind=kind, count_pingpong=track_pair)
    if not decision.allow:
        if decision.send_notice:
            _send_notice(rt, team_id, channel_id, root_id, thread, decision.reason)
        raise OpsError("已达到回复上限，请改用新开一条频道消息，并写上来源线程")
    _graph_reply(rt, team_id, channel_id, root_id, text, people)
    record_reply(thread, peer, now, count_pingpong=track_pair, kind=kind)
    _mark_channel(rt, team_id, channel_id, now)
    rt.state.save()
    return "reply"


def _graph_reply(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    root_id: str,
    text: str,
    people: list[dict[str, Any]],
) -> None:
    if rt.graph is None:
        raise OpsError("还没有 Graph 客户端")
    html, mentions = build_mention_message(text, people)
    try:
        rt.graph.send_reply(team_id, channel_id, root_id, html, mentions)
    except ClientError as exc:
        if exc.status in (403, 404):
            raise OpsError(texts.SEND_FORBIDDEN) from exc
        raise


def _graph_new(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    text: str,
    people: list[dict[str, Any]],
    suffix: str,
) -> None:
    if rt.graph is None:
        raise OpsError("还没有 Graph 客户端")
    html, mentions = build_mention_message(text, people, suffix=suffix)
    try:
        rt.graph.send_message(team_id, channel_id, html, mentions)
    except ClientError as exc:
        if exc.status in (403, 404):
            raise OpsError(texts.SEND_FORBIDDEN) from exc
        raise


def _send_notice(
    rt: Runtime,
    team_id: str,
    channel_id: str,
    root_id: str,
    thread: dict[str, Any],
    reason: str,
) -> None:
    notice = texts.NOTICES.get(reason, texts.NOTICE_MAX_REPLIES)
    html, mentions = build_mention_message(notice, [])
    try:
        rt.graph.send_reply(team_id, channel_id, root_id, html, mentions)
    except ClientError as exc:
        if exc.status in (403, 404):
            return
        raise
    record_notice(thread, reason)
    rt.state.save()
