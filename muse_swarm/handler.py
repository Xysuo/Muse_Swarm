"""Channel claim handling. Replies only when this user is really @-mentioned."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from muse_swarm import texts
from muse_swarm.commands import (
    ANNOUNCE_MEMBER,
    ASSIGN_LEADER,
    ASSIGN_MEMBER,
    KeywordCommandParser,
)
from muse_swarm.config import GuardSettings
from muse_swarm.graph import ClientError, GraphAuthError, RateLimitError, ServerError, TransientError
from muse_swarm.guard import can_reopen, evaluate, lock_thread, record_notice, record_reply, reopen
from muse_swarm.inbox import Inbox, inbox_dir_for
from muse_swarm.logging_setup import get_logger
from muse_swarm.mentions import build_mention_message, html_to_text, mentions_user, sender_of
from muse_swarm.protocol import parse_footer, strip_footer
from muse_swarm.roster import parse_role_claim
from muse_swarm.state import StateStore

logger = get_logger()

MENTION_LIMIT = 20
_HUMAN_IDENTITIES = {"aadUser", "personalMicrosoftAccountUser"}


class Handler:
    def __init__(
        self,
        *,
        graph: Any,
        state: StateStore,
        self_id: str,
        guard: GuardSettings | None = None,
        parser: KeywordCommandParser | None = None,
        owners: set[str] | None = None,
        channel_owners: dict[tuple[str, str], set[str]] | None = None,
        wake_command: str = "",
    ) -> None:
        self.graph = graph
        self.state = state
        self.self_id = self_id
        self.guard = guard or GuardSettings()
        self.parser = parser or KeywordCommandParser()
        self.owners = owners or set()
        self.channel_owners = channel_owners or {}
        self.wake_command = wake_command

    def handle(
        self,
        message: dict[str, Any],
        team_id: str,
        channel_id: str,
        now: datetime | None = None,
    ) -> str:
        now = now or datetime.now(timezone.utc)
        message_id = str(message.get("id") or "")
        if not message_id or self.state.is_processed(message_id):
            return "duplicate"
        result = self._handle(message, team_id, channel_id, now)
        created = message.get("createdDateTime") or None
        self.state.mark_processed(message_id, created)
        self.state.save()
        return result

    def close_thread(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        summary: str,
        now: datetime | None = None,
    ) -> str:
        """Leader delivery hook: @ the original requester once, then lock the thread."""
        now = now or datetime.now(timezone.utc)
        thread = self.state.thread(team_id, channel_id, root_id, now)
        requester_id = thread.get("requester_id")
        if not requester_id:
            lock_thread(thread, now)
            self.state.save()
            return "locked_without_requester"
        peer = {"id": requester_id, "displayName": thread.get("requester_name") or requester_id}
        html, mentions = build_mention_message(texts.DELIVERY_PREFIX, [peer], suffix=summary)
        decision = evaluate(thread, requester_id, now, self.guard)
        if decision.allow:
            if self._send(team_id, channel_id, root_id, html, mentions):
                record_reply(thread, requester_id, now)
        elif decision.send_notice:
            self._send_notice(team_id, channel_id, root_id, thread, decision.reason)
        lock_thread(thread, now)
        self.state.save()
        return "locked"

    def _handle(
        self,
        message: dict[str, Any],
        team_id: str,
        channel_id: str,
        now: datetime,
    ) -> str:
        sender = sender_of(message)
        if sender is None:
            return "ignored_sender"
        if sender["id"] == self.self_id:
            return "ignored_self"

        root_id = str(message.get("replyToId") or message.get("id"))
        text = ((message.get("body") or {}).get("content")) or ""
        mentions = message.get("mentions") or []
        intent = self.parser.intent_for(text, self.self_id, mentions)
        mentioned = mentions_user(message, self.self_id)
        claim = parse_role_claim(text)
        logger.info(
            "处理消息 id=%s intent=%s mentioned=%s",
            message.get("id"),
            intent.kind,
            mentioned,
        )

        observed_claim = False
        if claim is not None and claim.kind == "self":
            self.state.upsert_roster(
                team_id,
                channel_id,
                sender["id"],
                sender["displayName"],
                claim.role,
                claim.specialty,
            )
            self._enqueue(
                kind="claim",
                message=message,
                team_id=team_id,
                channel_id=channel_id,
                root_id=root_id,
                sender=sender,
                text=text,
                task_id=root_id,
            )
            observed_claim = True

        if intent.kind == ANNOUNCE_MEMBER and self.state.role_of(team_id, channel_id) == "leader":
            status = self.state.member_status(team_id, channel_id, sender["id"])
            if status not in ("invited", "confirmed"):
                return "ignored_not_invited"
            self.state.upsert_member(
                team_id,
                channel_id,
                sender["id"],
                sender["displayName"],
                "confirmed",
            )
            thread = self.state.thread(team_id, channel_id, root_id, now)
            thread["last_activity"] = now.isoformat()
            self.state.save()
            return "recorded_member"

        if not mentioned:
            return "observed_claim" if observed_claim else "ignored_not_mentioned"

        thread = self.state.thread(team_id, channel_id, root_id, now)
        if not self._root_task_closed(team_id, channel_id, root_id) and can_reopen(
            thread, sender["id"], now, self.guard
        ):
            logger.info("下单人再次 @，重新打开线程 %s", root_id)
            reopen(thread, now)

        if intent.kind == ASSIGN_LEADER:
            if not self._leader_allowed(sender, team_id, channel_id):
                logger.warning(
                    "拒绝非授权用户指派组长 id=%s identity=%s",
                    sender["id"],
                    sender.get("userIdentityType") or "",
                )
                return "ignored_not_owner"
            self._remember_requester(thread, sender)
            return self._claim_leader(team_id, channel_id, root_id, thread, sender, now)
        if intent.kind == ASSIGN_MEMBER:
            return self._claim_member(team_id, channel_id, root_id, thread, sender, now)
        if claim is not None and claim.kind == "order":
            return self._claim_ordered_role(
                team_id, channel_id, root_id, thread, sender, now, claim.role, claim.specialty
            )

        footer = parse_footer(text)
        footer_kind = footer.get("kind") or ""
        if footer_kind in {"report", "refuse", "review"}:
            applied = self._apply_member_update(team_id, channel_id, footer, text, sender)
            self._enqueue(
                kind=footer_kind if applied else "mention",
                message=message,
                team_id=team_id,
                channel_id=channel_id,
                root_id=root_id,
                sender=sender,
                text=text,
                task_id=footer.get("task") or root_id,
            )
            if applied:
                return f"recorded_{footer_kind}"
        if footer_kind == "assign":
            accepted = self._mirror_assignment(team_id, channel_id, root_id, footer)
            self._enqueue(
                kind="assignment" if accepted else "wrong_role",
                message=message,
                team_id=team_id,
                channel_id=channel_id,
                root_id=root_id,
                sender=sender,
                text=text,
                task_id=footer.get("task") or root_id,
            )
            return "queued_assignment" if accepted else "rejected_wrong_role"

        if not message.get("replyToId") and not thread.get("requester_id"):
            self._remember_requester(thread, sender)
        kind = "peer" if any(word in html_to_text(text) for word in ("协助", "接口", "上游")) else "mention"
        self._enqueue(
            kind=kind,
            message=message,
            team_id=team_id,
            channel_id=channel_id,
            root_id=root_id,
            sender=sender,
            text=text,
            task_id=root_id,
        )
        return "ignored_no_intent"

    def _claim_leader(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        thread: dict[str, Any],
        sender: dict[str, str],
        now: datetime,
    ) -> str:
        already = self.state.role_of(team_id, channel_id) == "leader"
        self.state.set_role(
            team_id,
            channel_id,
            "leader",
            requester_id=sender["id"],
            requester_name=sender["displayName"],
            now=now,
        )
        self._note_self_role(team_id, channel_id, "leader")
        self._remember_requester(thread, sender)
        self.state.save()
        try:
            members = self.graph.list_members(team_id, channel_id)
            fetch_failed = False
        except ClientError as exc:
            if exc.status in (403, 404):
                logger.error("%s", texts.MEMBER_FORBIDDEN)
            else:
                logger.warning("拉取频道成员失败: %s", exc)
            members = []
            fetch_failed = True
        except (RateLimitError, ServerError, GraphAuthError, TransientError):
            raise

        known = self.state.member_ids(team_id, channel_id)
        newcomers = []
        for member in members:
            user_id = member["id"]
            if user_id in (self.self_id, sender["id"]) or user_id in known:
                continue
            newcomers.append(member)

        if fetch_failed and not newcomers:
            html, mentions = build_mention_message(texts.LEADER_MEMBERS_UNAVAILABLE, [])
            self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, mentions)
            return "claimed_leader_members_unavailable"
        if not newcomers:
            html, mentions = build_mention_message(
                texts.LEADER_ALREADY if already else texts.LEADER_SOLO,
                [],
            )
            self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, mentions)
            return "claimed_leader_solo" if not already else "leader_already"

        for index, batch in enumerate(_chunks(newcomers, MENTION_LIMIT)):
            prefix = texts.LEADER_INVITE_PREFIX if index == 0 else texts.LEADER_INVITE_MORE
            html, mentions = build_mention_message(prefix, batch)
            sent = self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, mentions)
            if not sent:
                break
            for member in batch:
                self.state.upsert_member(
                    team_id,
                    channel_id,
                    member["id"],
                    member["displayName"],
                    "invited",
                    user_identity_type=member.get("userIdentityType") or "aadUser",
                )
            self.state.save()
        return "claimed_leader"

    def _claim_member(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        thread: dict[str, Any],
        sender: dict[str, str],
        now: datetime,
    ) -> str:
        if self.state.role_of(team_id, channel_id) == "leader":
            html, mentions = build_mention_message(texts.LEADER_ALREADY, [])
            self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, mentions)
            return "kept_leader"
        already = self.state.role_of(team_id, channel_id) == "member"
        self.state.set_role(team_id, channel_id, "member", now=now)
        self._note_self_role(team_id, channel_id, "member")
        channel = self.state.channel(team_id, channel_id)
        channel["invited_by"] = sender["id"]
        if not thread.get("requester_id"):
            self._remember_requester(thread, sender)
        self.state.save()
        if already:
            html, mentions = build_mention_message(texts.MEMBER_ALREADY, [])
        else:
            html, mentions = build_mention_message(
                texts.MEMBER_CLAIM_PREFIX,
                [sender],
                suffix=texts.MEMBER_CLAIM_SUFFIX,
            )
        self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, mentions)
        return "claimed_member" if not already else "member_already"

    def _reply(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        thread: dict[str, Any],
        peer_id: str,
        now: datetime,
        html: str,
        mentions: list[dict[str, Any]],
    ) -> bool:
        decision = evaluate(thread, peer_id, now, self.guard)
        if not decision.allow:
            if decision.send_notice:
                self._send_notice(team_id, channel_id, root_id, thread, decision.reason)
            else:
                logger.info("线程 %s 已停止回复：%s", root_id, decision.reason)
            return False
        if not self._send(team_id, channel_id, root_id, html, mentions):
            return False
        record_reply(thread, peer_id, now)
        self.state.save()
        return True

    def _send(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        html: str,
        mentions: list[dict[str, Any]],
    ) -> bool:
        try:
            self.graph.send_reply(team_id, channel_id, root_id, html, mentions)
        except ClientError as exc:
            if exc.status in (403, 404):
                logger.error("%s root=%s", texts.SEND_FORBIDDEN, root_id)
                self.state.save()
                return False
            raise
        return True

    def _send_notice(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        thread: dict[str, Any],
        reason: str,
    ) -> None:
        notice = texts.NOTICES.get(reason, texts.NOTICE_MAX_REPLIES)
        html, mentions = build_mention_message(notice, [])
        if not self._send(team_id, channel_id, root_id, html, mentions):
            return
        record_notice(thread, reason)
        self.state.save()
        logger.info("线程 %s 已发送一次上限说明：%s", root_id, reason)

    def _leader_allowed(
        self,
        sender: dict[str, str],
        team_id: str | None = None,
        channel_id: str | None = None,
    ) -> bool:
        identity = sender.get("userIdentityType") or ""
        if identity and identity not in _HUMAN_IDENTITIES:
            return False
        owners = self.owners
        if team_id and channel_id:
            specific = self.channel_owners.get((team_id, channel_id))
            if specific:
                owners = specific
        if owners and sender["id"] not in owners:
            return False
        return True

    def _claim_ordered_role(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        thread: dict[str, Any],
        sender: dict[str, str],
        now: datetime,
        role: str,
        specialty: str,
    ) -> str:
        if role == "leader":
            if not self._leader_allowed(sender, team_id, channel_id):
                return "ignored_not_owner"
            self._remember_requester(thread, sender)
            self._note_self_role(team_id, channel_id, "leader", specialty)
            return self._claim_leader(team_id, channel_id, root_id, thread, sender, now)
        if role == "member":
            return self._claim_member(team_id, channel_id, root_id, thread, sender, now)
        self.state.set_role(team_id, channel_id, role, now=now)
        self._note_self_role(team_id, channel_id, role, specialty)
        self.state.save()
        ack = f"我已认领本频道 {role}。"
        if specialty:
            ack += f"专长：{specialty}"
        html, mentions = build_mention_message(ack, [])
        self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, mentions)
        return "claimed_role"

    def _note_self_role(self, team_id: str, channel_id: str, role: str, specialty: str = "") -> None:
        name = str(self.state.data.get("self_name") or self.self_id)
        self.state.upsert_roster(team_id, channel_id, self.self_id, name, role, specialty)

    def _root_task_closed(self, team_id: str, channel_id: str, root_id: str) -> bool:
        task = self.state.task_on_root(team_id, channel_id, root_id)
        return bool(task and task.get("status") == "closed")

    def _enqueue(
        self,
        *,
        kind: str,
        message: dict[str, Any],
        team_id: str,
        channel_id: str,
        root_id: str,
        sender: dict[str, str],
        text: str,
        task_id: str,
    ) -> None:
        message_id = str(message.get("id") or "")
        if not message_id:
            return
        Inbox(inbox_dir_for(self.state.path), self.wake_command).write(
            {
                "id": message_id,
                "kind": kind,
                "team_id": team_id,
                "channel_id": channel_id,
                "task_id": task_id,
                "thread_id": root_id,
                "message_id": message_id,
                "sender_id": sender.get("id") or "",
                "sender_name": sender.get("displayName") or "",
                "text": html_to_text(text)[:500],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )

    def _apply_member_update(
        self,
        team_id: str,
        channel_id: str,
        footer: dict[str, str],
        text: str,
        sender: dict[str, str],
    ) -> bool:
        if self.state.role_of(team_id, channel_id) != "leader":
            return False
        task = self.state.get_task(team_id, channel_id, footer.get("task") or "")
        if task is None or task.get("status") == "closed":
            return False
        kind = footer.get("kind") or ""
        for sub in task.get("subtasks") or []:
            if sub.get("id") != footer.get("sub"):
                continue
            plain = strip_footer(text)
            if kind == "report":
                if sub.get("assignee_id") and sender["id"] != sub.get("assignee_id"):
                    return False
                sub["status"] = "done"
                sub["report"] = plain
            elif kind == "refuse":
                if sub.get("assignee_id") and sender["id"] != sub.get("assignee_id"):
                    return False
                sub["status"] = "refused"
                sub["refuse_reason"] = plain
            elif kind == "review":
                roster_role = ""
                for person in self.state.roster_of(team_id, channel_id):
                    if person.get("id") == sender["id"]:
                        roster_role = str(person.get("role") or "")
                if roster_role not in {"reviewer", "supervisor"}:
                    return False
                sub.setdefault("reviews", []).append({"from": sender["id"], "text": plain})
            else:
                return False
            self.state.put_task(team_id, channel_id, task)
            return True
        return False

    def _mirror_assignment(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        footer: dict[str, str],
    ) -> bool:
        required = footer.get("role") or ""
        own = self.state.role_of(team_id, channel_id)
        if not required or own != required:
            logger.info("拒绝不属于本机 role=%s 的派发，需要 %s", own or "", required)
            return False
        task_id = footer.get("task") or root_id
        sub_id = footer.get("sub") or ""
        task = self.state.get_task(team_id, channel_id, task_id) or {
            "id": task_id,
            "root_id": root_id,
            "leader_id": footer.get("leader") or "",
            "requester_id": "",
            "requester_name": "",
            "status": "open",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "subtasks": [],
        }
        task["leader_id"] = footer.get("leader") or task.get("leader_id") or ""
        task["root_id"] = root_id
        task["status"] = "open"
        found = None
        for sub in task.setdefault("subtasks", []):
            if sub.get("id") == sub_id:
                found = sub
                break
        if found is None:
            found = {"id": sub_id, "title": "", "depends_on": [], "reviews": []}
            task["subtasks"].append(found)
        found["role"] = required
        found["status"] = "assigned"
        found["assignee_id"] = self.self_id
        self.state.put_task(team_id, channel_id, task)
        return True

    @staticmethod
    def _remember_requester(thread: dict[str, Any], sender: dict[str, str]) -> None:
        thread["requester_id"] = sender["id"]
        thread["requester_name"] = sender["displayName"]


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[index : index + size] for index in range(0, len(items), size)]
