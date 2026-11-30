"""Channel claim handling. Replies only when this user is really @-mentioned."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from muse_swarm import texts
from muse_swarm.commands import (
    ANNOUNCE_MEMBER,
    ASSIGN_LEADER,
    ASSIGN_MEMBER,
    KeywordCommandParser,
    intent_for_user,
    role_bindings,
)
from muse_swarm.config import GuardSettings
from muse_swarm.graph import ClientError, GraphAuthError, RateLimitError, ServerError, TransientError
from muse_swarm.guard import can_reopen, evaluate, lock_thread, record_notice, record_reply, reopen
from muse_swarm.inbox import Inbox, inbox_dir_for
from muse_swarm.logging_setup import get_logger
from muse_swarm.graph import ClientError
from muse_swarm.mentions import (
    addressed_by_name,
    at_tags,
    build_mention_message,
    html_to_text,
    mention_users,
    mentions_incomplete,
    mentions_user,
    same_user,
    sender_of,
)
from muse_swarm.protocol import parse_footer, strip_footer
from muse_swarm.roster import normalize_role, parse_role_claim, parse_specialty_report
from muse_swarm.state import StateStore

logger = get_logger()

MENTION_LIMIT = 20
_HUMAN_IDENTITIES = {"aadUser", "personalMicrosoftAccountUser", "discordUser"}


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
        if result == "deferred_role":
            return result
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

        message = self._fill_mentions(message, team_id, channel_id)
        root_id = str(message.get("replyToId") or message.get("id"))
        text = ((message.get("body") or {}).get("content")) or ""
        mentions = message.get("mentions") or []
        intent = self.parser.intent_for(text, self.self_id, mentions)
        mentioned = mentions_user(message, self.self_id)
        # Also treat name / role-title address as a mention when there is no real @ of anyone.
        if not mentioned and not mention_users(message):
            self_name = str(self.state.data.get("self_name") or "")
            is_leader = self.state.role_of(team_id, channel_id) == "leader"
            if addressed_by_name(text, self_name, is_leader):
                mentioned = True
                logger.info("按名字/称呼点到本机 id=%s name=%s", message.get("id"), self_name)
        claim = parse_role_claim(text)
        logger.info(
            "处理消息 id=%s intent=%s mentioned=%s",
            message.get("id"),
            intent.kind,
            mentioned,
        )

        observed_claim = False
        if self._observe_leader_designation(team_id, channel_id, sender, text, mentions, claim):
            if not mentioned:
                return "observed_leader"

        role_order = self._observe_role_order(
            message, team_id, channel_id, root_id, sender, text, mentions, claim, now
        )
        if role_order:
            return role_order

        if claim is not None and claim.kind == "self":
            self._observe_self_claim(team_id, channel_id, root_id, sender, claim, message)
            observed_claim = True

        report = parse_specialty_report(text)
        if report is not None:
            specialty, intent = report
            self.state.note_intent(
                team_id,
                channel_id,
                sender["id"],
                sender["displayName"],
                intent,
                specialty,
            )
            self.state.save()
            self._prompt_leader(
                team_id,
                channel_id,
                root_id,
                f"specialty-{message.get('id')}",
                f"{sender['displayName']} 自报专长：{specialty or intent}，请给组员分配 role",
                sender,
            )
            if not mentioned and claim is None:
                return "observed_specialty"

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
            self._prompt_leader(
                team_id,
                channel_id,
                root_id,
                f"join-{message.get('id')}",
                f"新组员 {sender['displayName']} 已加入，请给组员分配 role",
                sender,
            )
            return "recorded_member"

        footer = parse_footer(text)
        footer_kind = footer.get("kind") or ""
        if footer_kind == "request" and mentioned:
            self._enqueue(
                kind="peer_request",
                message=message,
                team_id=team_id,
                channel_id=channel_id,
                root_id=root_id,
                sender=sender,
                text=text,
                task_id=footer.get("task") or root_id,
            )
            return "queued_peer_request"
        if footer_kind == "assign" and _assign_is_for(footer, self.self_id, mentioned):
            accepted = self._mirror_assignment(team_id, channel_id, root_id, footer, now)
            if accepted and not mentioned:
                logger.info("凭派单标记 to=%s 接到任务，mentions 里没有本机", footer.get("to") or "")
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
        if footer_kind in {"ack", "progress", "blocked", "report", "refuse", "review"}:
            if self.state.role_of(team_id, channel_id) == "leader":
                applied = self._apply_member_update(
                    team_id, channel_id, footer, text, sender, now=now
                )
                if applied or mentioned:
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
                if mentioned:
                    return "seen_marker"
                return "ignored_marker"

        if not mentioned:
            # Human natural language with no @: the channel leader still takes it.
            # Other Muses stay quiet so the channel is not flooded.
            plain = html_to_text(text)
            identity = sender.get("userIdentityType") or ""
            is_human = identity in _HUMAN_IDENTITIES
            is_leader = self.state.role_of(team_id, channel_id) == "leader"
            if is_human and is_leader and len(plain) >= 40 and not mention_users(message):
                logger.info("人类自然语言无 @，组长接过 id=%s", message.get("id"))
                self._enqueue(
                    kind="mention",
                    message=message,
                    team_id=team_id,
                    channel_id=channel_id,
                    root_id=root_id,
                    sender=sender,
                    text=text,
                    task_id=root_id,
                )
                return "leader_took_natural"
            logger.debug(
                "跳过消息 id=%s：没 @ 本机，也不是派给本机的派单 footer=%s mentions=%s at=%s",
                message.get("id"),
                footer_kind or "-",
                ",".join(person["id"] for person in mention_users(message)) or "-",
                ",".join(f"{index}:{label}" for index, label in at_tags(text)) or "-",
            )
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
            # Only the Muse nearest to the 认领 verb should take the order.
            # 「@Muse 1 你让 @Muse 2 认领组员」 should not make Muse 1 claim member.
            if not self._order_targets_self(text, mentions, claim):
                return "observed_order"
            # A leader should not demote itself on a casual member claim.
            if claim.role == "member" and self.state.role_of(team_id, channel_id) == "leader":
                logger.info("已是组长，忽略组员认领 id=%s", message.get("id"))
                return "ignored_leader_demotion"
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
        self.state.record_designation(
            team_id,
            channel_id,
            self.self_id,
            sender["id"],
            sender["displayName"],
        )
        self._remember_requester(thread, sender)
        self.state.save()
        self._prompt_leader(
            team_id,
            channel_id,
            root_id,
            f"roles-{root_id}",
            "请给组员分配 role",
            sender,
        )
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

    def _observe_leader_designation(
        self,
        team_id: str,
        channel_id: str,
        sender: dict[str, str],
        text: str,
        mentions: list[Any],
        claim: Any,
    ) -> bool:
        """Remember who the human named as leader. Other VMs learn this from the same message."""
        targets = _leader_targets(text, mentions, claim)
        if not targets:
            return False
        if not self._leader_allowed(sender, team_id, channel_id):
            return False
        leader_id, _leader_name = targets[0]
        self.state.record_designation(
            team_id,
            channel_id,
            leader_id,
            sender["id"],
            sender["displayName"],
        )
        for user_id, name in targets:
            self.state.upsert_roster(team_id, channel_id, user_id, name, "leader")
        self.state.save()
        return True

    def _observe_role_order(
        self,
        message: dict[str, Any],
        team_id: str,
        channel_id: str,
        root_id: str,
        sender: dict[str, str],
        text: str,
        mentions: list[Any],
        claim: Any,
        now: datetime,
    ) -> str:
        footer = parse_footer(text)
        if footer.get("kind") == "role":
            return self._apply_role_message(
                team_id, channel_id, root_id, sender, text, mentions, footer, now
            )
        if claim is None or claim.kind != "order" or claim.role in {"leader", "member"}:
            return ""
        decision = self._role_sender_status(sender, team_id, channel_id)
        if decision == "defer":
            logger.info("角色分配先记下，等组长确定后再看 sender=%s", sender["id"])
            return "deferred_role"
        if decision != "allow":
            logger.warning("忽略非授权的角色分配 sender=%s role=%s", sender["id"], claim.role)
            if mentions_user(message, self.self_id):
                return "ignored_role_order"
            return ""
        people = _mentioned_people(mentions)
        if not people:
            return ""
        self_targeted = False
        for user_id, name in people:
            self.state.upsert_roster(team_id, channel_id, user_id, name, claim.role, claim.specialty)
            if user_id == self.self_id:
                self.state.set_role(team_id, channel_id, claim.role, now=now)
                self_targeted = True
        self.state.save()
        if not self_targeted:
            return "observed_role"
        thread = self.state.thread(team_id, channel_id, root_id, now)
        ack = f"我已认领本频道 {claim.role}。"
        if claim.specialty:
            ack += f"专长：{claim.specialty}"
        html, built = build_mention_message(ack, [])
        self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, built)
        return "claimed_role"

    def _apply_role_message(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        sender: dict[str, str],
        text: str,
        mentions: list[Any],
        footer: dict[str, str],
        now: datetime,
    ) -> str:
        role = normalize_role(footer.get("role") or "")
        user_id = footer.get("user") or ""
        if role == "leader":
            logger.warning("拒绝分配 leader sender=%s", sender["id"])
            return "rejected_assign_leader"
        if not role or not user_id:
            logger.warning("忽略无法识别的角色分配 sender=%s", sender["id"])
            return "ignored_role_order"
        decision = self._role_sender_status(sender, team_id, channel_id)
        if decision == "defer":
            logger.info("角色分配先记下，等组长确定后再看 sender=%s", sender["id"])
            return "deferred_role"
        if decision != "allow":
            logger.warning("忽略非授权的角色分配 sender=%s role=%s", sender["id"], role)
            return "ignored_role_order"
        named = {uid: name for uid, name in _mentioned_people(mentions)}
        specialty = _trailing_specialty(text)
        self.state.upsert_roster(
            team_id,
            channel_id,
            user_id,
            named.get(user_id, user_id),
            role,
            specialty,
        )
        if user_id != self.self_id:
            self.state.save()
            return "observed_role"
        self.state.set_role(team_id, channel_id, role, now=now)
        self.state.save()
        thread = self.state.thread(team_id, channel_id, root_id, now)
        ack = f"我已认领本频道 {role}。"
        if specialty:
            ack += f"专长：{specialty}"
        html, built = build_mention_message(ack, [])
        self._reply(team_id, channel_id, root_id, thread, sender["id"], now, html, built)
        return "claimed_role"

    def _role_sender_status(self, sender: dict[str, str], team_id: str, channel_id: str) -> str:
        if self._role_assign_allowed(sender, team_id, channel_id):
            return "allow"
        node = self.state.channel(team_id, channel_id)
        # Accept assignments from someone already recorded as leader in the roster,
        # even if the formal designation phrase was missed.
        for person in self.state.roster_of(team_id, channel_id):
            if person.get("id") == sender["id"] and person.get("role") == "leader":
                return "allow"
        if not node.get("designated_leader_id"):
            return "defer"
        return "deny"

    def _role_assign_allowed(self, sender: dict[str, str], team_id: str, channel_id: str) -> bool:
        sender_id = sender["id"]
        owners = set(self.owners)
        specific = self.channel_owners.get((team_id, channel_id))
        if specific:
            owners = set(specific)
        if owners and sender_id in owners:
            return True
        node = self.state.channel(team_id, channel_id)
        if not owners:
            designated_by = str(node.get("designated_by_id") or "")
            if designated_by and sender_id == designated_by:
                return True
        for person in self.state.roster_of(team_id, channel_id):
            if person.get("id") == sender_id and person.get("role") == "leader":
                return True
        return False

    def _observe_self_claim(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        sender: dict[str, str],
        claim: Any,
        message: dict[str, Any],
    ) -> None:
        if claim.role == "leader":
            designated = str(self.state.channel(team_id, channel_id).get("designated_leader_id") or "")
            if sender["id"] != designated:
                logger.info("忽略未经真人指定的组长自认领 id=%s", sender["id"])
            else:
                self.state.upsert_roster(
                    team_id,
                    channel_id,
                    sender["id"],
                    sender["displayName"],
                    "leader",
                    claim.specialty,
                )
        elif claim.role == "member":
            current = _roster_role(self.state, team_id, channel_id, sender["id"])
            if current not in ("", "member"):
                self.state.note_intent(
                    team_id,
                    channel_id,
                    sender["id"],
                    sender["displayName"],
                    "",
                    claim.specialty,
                )
            else:
                self.state.upsert_roster(
                    team_id,
                    channel_id,
                    sender["id"],
                    sender["displayName"],
                    "member",
                    claim.specialty,
                )
            self._prompt_leader(
                team_id,
                channel_id,
                root_id,
                f"join-{message.get('id')}",
                f"新组员 {sender['displayName']} 已加入，请给组员分配 role",
                sender,
            )
        else:
            current = _roster_role(self.state, team_id, channel_id, sender["id"])
            self.state.note_intent(
                team_id,
                channel_id,
                sender["id"],
                sender["displayName"],
                claim.role,
                claim.specialty,
            )
            if current != claim.role:
                self._prompt_leader(
                    team_id,
                    channel_id,
                    root_id,
                    f"intent-{message.get('id')}",
                    f"{sender['displayName']} 自报专长：{claim.specialty or claim.role}，请给组员分配 role",
                    sender,
                )
        self._enqueue(
            kind="claim",
            message=message,
            team_id=team_id,
            channel_id=channel_id,
            root_id=root_id,
            sender=sender,
            text=((message.get("body") or {}).get("content")) or "",
            task_id=root_id,
        )
        self.state.save()

    def _prompt_leader(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        event_id: str,
        text: str,
        sender: dict[str, str],
    ) -> None:
        if self.state.role_of(team_id, channel_id) != "leader":
            return
        self._enqueue(
            kind="assign_roles",
            message={"id": event_id},
            team_id=team_id,
            channel_id=channel_id,
            root_id=root_id,
            sender=sender,
            text=text,
            task_id=root_id,
        )

    def _order_targets_self(self, text: str, mentions: list[Any], claim: Any) -> bool:
        """True when this Muse is the intended target of a 认领 order.

        If several people are @-mentioned, the order applies to the one whose
        mention sits nearest before the 认领 verb. 「@Muse 1 你让 @Muse 2 认领组员」
        targets Muse 2, not Muse 1. A lone mention of this Muse also counts.
        """
        from muse_swarm.mentions import html_to_text
        plain = html_to_text(text or "")
        # Find the 认领 that produced this claim.
        idx = plain.find("认领")
        if idx < 0:
            return mentions_user({"mentions": mentions}, self.self_id)
        # Collect mention positions. Graph messages use <at id="N">; Discord
        # normalizes those to the same form. Also accept plain @Name.
        people = _mentioned_people(mentions)
        if not people:
            return False
        # Prefer the mention whose label appears latest before 认领.
        best_id = ""
        best_pos = -1
        for user_id, name in people:
            pos = plain.rfind(name, 0, idx)
            if pos > best_pos:
                best_pos = pos
                best_id = user_id
        if best_id:
            return best_id == self.self_id
        # No name found before the verb; if only one person was mentioned, use them.
        if len(people) == 1:
            return people[0][0] == self.self_id
        return False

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
        logger.warning("忽略非授权的角色分配 sender=%s role=%s", sender["id"], role)
        return "ignored_role_order"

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
        visible = html_to_text(text)[:500]
        if kind == "assignment" and "task ack" not in visible:
            visible = (visible + " 先在原线程用 task ack 确认已接到再开工；中途进度用 task progress，不要用 task report 报进度。").strip()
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
                "text": visible[:500],
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        # wake_command 只是在本进程跑一条 shell，输出进日志，hook runner 读不到，
        # 叫不醒 worker。真正叫醒的是 hook 脚本打出的 wake 行。
        logger.info("收件箱事件已写，等 hook 叫醒 kind=%s id=%s", kind, message_id)

    def _apply_member_update(
        self,
        team_id: str,
        channel_id: str,
        footer: dict[str, str],
        text: str,
        sender: dict[str, str],
        now: datetime | None = None,
    ) -> bool:
        if self.state.role_of(team_id, channel_id) != "leader":
            return False
        task = self.state.get_task(team_id, channel_id, footer.get("task") or "")
        if task is None or task.get("status") == "closed":
            return False
        kind = footer.get("kind") or ""
        moment = now or datetime.now(timezone.utc)
        active = {"assigned", "acked", "in_progress", "blocked"}
        for sub in task.get("subtasks") or []:
            if sub.get("id") != footer.get("sub"):
                continue
            plain = strip_footer(text)
            if sub.get("assignee_id") and sender["id"] != sub.get("assignee_id") and kind != "review":
                return False
            if kind == "ack":
                if sub.get("status") != "assigned":
                    return False
                sub["status"] = "acked"
                sub["acked_at"] = moment.isoformat()
            elif kind == "progress":
                if sub.get("status") not in {"acked", "in_progress", "blocked"}:
                    return False
                sub["status"] = "in_progress"
                sub["last_progress"] = plain
                sub["last_progress_at"] = moment.isoformat()
                sub["blocked_reason"] = ""
                sub["blocked_need"] = ""
            elif kind == "blocked":
                if sub.get("status") not in active:
                    return False
                reason, _, need = plain.partition("需要：")
                sub["status"] = "blocked"
                sub["blocked_reason"] = reason.strip()
                sub["blocked_need"] = need.split("来源线程", 1)[0].strip()
                sub["blocked_notified"] = False
            elif kind == "report":
                if sub.get("status") not in active:
                    return False
                sub["status"] = "done"
                sub["report"] = plain
            elif kind == "refuse":
                if sub.get("status") not in active:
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

    def _fill_mentions(
        self,
        message: dict[str, Any],
        team_id: str,
        channel_id: str,
    ) -> dict[str, Any]:
        if not mentions_incomplete(message):
            return message
        root_id = str(message.get("replyToId") or "")
        message_id = str(message.get("id") or "")
        try:
            if root_id and hasattr(self.graph, "get_reply"):
                fetched = self.graph.get_reply(team_id, channel_id, root_id, message_id)
            elif hasattr(self.graph, "get_channel_message"):
                fetched = self.graph.get_channel_message(team_id, channel_id, message_id)
            else:
                return message
        except ClientError as exc:
            logger.debug("单独读取消息失败 id=%s %s", message_id, exc)
            return message
        if not isinstance(fetched, dict):
            return message
        if fetched.get("mentions"):
            message["mentions"] = fetched["mentions"]
        fetched_body = (fetched.get("body") or {}).get("content")
        if fetched_body:
            message["body"] = fetched["body"]
        logger.debug("已按消息 id 补全 mentions id=%s", message_id)
        return message

    def _mirror_assignment(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        footer: dict[str, str],
        now: datetime | None = None,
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
        found["assigned_at"] = (now or datetime.now(timezone.utc)).isoformat()
        self.state.put_task(team_id, channel_id, task)
        return True

    @staticmethod
    def _remember_requester(thread: dict[str, Any], sender: dict[str, str]) -> None:
        thread["requester_id"] = sender["id"]
        thread["requester_name"] = sender["displayName"]


def describe_message(message: dict[str, Any], self_id: str) -> str:
    """Plain-text diagnosis for one Graph message. Does not print tokens."""
    text = ((message.get("body") or {}).get("content")) or ""
    footer = parse_footer(text)
    mentioned = mentions_user(message, self_id)
    kind = footer.get("kind") or ""
    if kind == "assign" and _assign_is_for(footer, self_id, mentioned):
        decision = "会当作派给本机的派单"
    elif mentioned:
        decision = "有 @ 本机"
    elif kind == "assign":
        decision = "是派单，但不是派给本机"
    else:
        decision = "没 @ 本机，也不是派给本机的派单"
    sender = sender_of(message) or {}
    people = mention_users(message)
    footer_text = " ".join(f"{key}={value}" for key, value in footer.items()) or "-"
    return "\n".join(
        [
            f"id={message.get('id') or '-'}",
            f"replyTo={message.get('replyToId') or '-'}",
            f"from={sender.get('id') or '-'} {sender.get('displayName') or ''}".rstrip(),
            f"created={message.get('createdDateTime') or '-'}",
            f"lastModified={message.get('lastModifiedDateTime') or '-'}",
            f"mentions={', '.join(person['id'] + ':' + person['displayName'] for person in people) or '-'}",
            f"at={', '.join(index + ':' + label for index, label in at_tags(text)) or '-'}",
            f"footer={footer_text}",
            f"mentioned={'yes' if mentioned else 'no'}",
            f"decision={decision}",
        ]
    )


def _assign_is_for(footer: dict[str, str], self_id: str, mentioned: bool) -> bool:
    target = footer.get("to") or ""
    if target:
        return same_user(target, self_id)
    return mentioned


def _chunks(items: list[Any], size: int) -> list[list[Any]]:
    return [items[index : index + size] for index in range(0, len(items), size)]


def _mentioned_people(mentions: list[Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for item in mentions or []:
        if not isinstance(item, dict):
            continue
        user = (item.get("mentioned") or {}).get("user") or {}
        user_id = str(user.get("id") or "")
        if not user_id or user_id in seen:
            continue
        seen.add(user_id)
        found.append((user_id, str(user.get("displayName") or user_id)))
    return found


def _leader_targets(text: str, mentions: list[Any], claim: Any) -> list[tuple[str, str]]:
    """Leader targets come only from Graph mentions, never from a typed @name."""
    named = {user_id: name for user_id, name in _mentioned_people(mentions)}
    if not named:
        return []
    found: list[tuple[str, str]] = []
    seen: set[str] = set()
    for role, users in role_bindings(text, mentions):
        if role != ASSIGN_LEADER:
            continue
        for user_id in users:
            if not user_id or user_id in seen:
                continue
            seen.add(user_id)
            found.append((user_id, named.get(user_id, user_id)))
    if found:
        return found
    if claim is not None and claim.kind == "order" and claim.role == "leader" and named:
        return list(named.items())
    if named and intent_for_user(text, "", mentions).kind == ASSIGN_LEADER:
        return list(named.items())
    return []


def _roster_role(state: Any, team_id: str, channel_id: str, user_id: str) -> str:
    for person in state.roster_of(team_id, channel_id):
        if person.get("id") == user_id:
            return str(person.get("role") or "")
    return ""


def _trailing_specialty(text: str) -> str:
    plain = strip_footer(text)
    match = re.search(r"(?:专长|擅长)\s*[:：]\s*(.+)$", plain)
    if not match:
        return ""
    return match.group(1).strip()
