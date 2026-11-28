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
from muse_swarm.logging_setup import get_logger
from muse_swarm.mentions import build_mention_message, mentions_user, sender_of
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
    ) -> None:
        self.graph = graph
        self.state = state
        self.self_id = self_id
        self.guard = guard or GuardSettings()
        self.parser = parser or KeywordCommandParser()
        self.owners = owners or set()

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
        logger.info(
            "处理消息 id=%s intent=%s mentioned=%s",
            message.get("id"),
            intent.kind,
            mentioned,
        )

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
            return "ignored_not_mentioned"

        thread = self.state.thread(team_id, channel_id, root_id, now)
        if can_reopen(thread, sender["id"], now, self.guard):
            logger.info("下单人再次 @，重新打开线程 %s", root_id)
            reopen(thread, now)

        if intent.kind == ASSIGN_LEADER:
            if not self._leader_allowed(sender):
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

    def _leader_allowed(self, sender: dict[str, str]) -> bool:
        identity = sender.get("userIdentityType") or ""
        if identity and identity not in _HUMAN_IDENTITIES:
            return False
        if self.owners and sender["id"] not in self.owners:
            return False
        return True

    @staticmethod
    def _remember_requester(thread: dict[str, Any], sender: dict[str, str]) -> None:
        thread["requester_id"] = sender["id"]
        thread["requester_name"] = sender["displayName"]


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[index : index + size] for index in range(0, len(items), size)]
