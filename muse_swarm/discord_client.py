"""Discord Gateway + REST transport for Muse Swarm.

Each Muse runs its own bot (own token) so they appear as distinct people in
the channel. Messages are normalized to the same shape the existing Handler
expects (Graph-style body, mentions, from, replyToId), so role claiming,
inbox, anti-loop and standup keep working unchanged.

The Gateway listener is the low-latency path. REST methods match the Graph
client surface the Handler and Poller already call.
"""

from __future__ import annotations

import asyncio
import os
import io
import json
import logging
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote

import requests

from muse_swarm.logging_setup import get_logger, redact

logger = get_logger()

DISCORD_API = "https://discord.com/api/v10"
DISCORD_GATEWAY = "wss://gateway.discord.gg/?v=10&encoding=json"

# Privileged intents we request. Message Content is required to read text.
INTENT_GUILDS = 1 << 0
INTENT_GUILD_MESSAGES = 1 << 9
INTENT_MESSAGE_CONTENT = 1 << 15
INTENT_GUILD_MEMBERS = 1 << 1
DEFAULT_INTENTS = INTENT_GUILDS | INTENT_GUILD_MESSAGES | INTENT_MESSAGE_CONTENT | INTENT_GUILD_MEMBERS


class DiscordError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        super().__init__(f"Discord {status} {code}: {redact(message)[:300]}")


class DiscordAuthError(DiscordError):
    pass


class DiscordClientError(DiscordError):
    pass


class DiscordRateLimitError(DiscordError):
    def __init__(self, retry_after: float, message: str = "") -> None:
        self.retry_after = retry_after
        super().__init__(429, "rate_limited", message or f"retry after {retry_after}")


def normalize_discord_message(raw: dict[str, Any], *, self_id: str = "") -> dict[str, Any]:
    """Turn a Discord message payload into the Graph-shaped dict the Handler uses.

    Fields the Handler reads:
      id, body.content, mentions[], from.user.id/displayName,
      createdDateTime, replyToId
    """
    author = raw.get("author") or {}
    author_id = str(author.get("id") or "")
    author_name = str(author.get("username") or author.get("global_name") or author_id)
    content = str(raw.get("content") or "")

    mentions: list[dict[str, Any]] = []
    for idx, mention in enumerate(raw.get("mentions") or []):
        if not isinstance(mention, dict):
            continue
        uid = str(mention.get("id") or "")
        if not uid:
            continue
        name = str(mention.get("username") or mention.get("global_name") or uid)
        mentions.append(
            {
                "id": idx,
                "mentionText": name,
                "mentioned": {
                    "user": {
                        "id": uid,
                        "displayName": name,
                        "userIdentityType": "discordUser",
                    }
                },
            }
        )

    # Discord mentions are <id> in content; rewrite to the <at id> form the
    # mentions helpers understand so name-address and real-@ both work.
    body_html = content
    for mention in mentions:
        uid = mention["mentioned"]["user"]["id"]
        label = mention["mentionText"]
        body_html = body_html.replace(f"<@{uid}>", f'<at id="{mention["id"]}">{label}</at>')
        body_html = body_html.replace(f"<@!{uid}>", f'<at id="{mention["id"]}">{label}</at>')

    attachments = []
    for att in raw.get("attachments") or []:
        if isinstance(att, dict) and att.get("url"):
            attachments.append(
                {
                    "id": str(att.get("id") or ""),
                    "name": str(att.get("filename") or "file"),
                    "url": str(att.get("url")),
                    "contentType": str(att.get("content_type") or ""),
                    "size": int(att.get("size") or 0),
                }
            )

    reply_to = None
    ref = raw.get("message_reference") or {}
    if isinstance(ref, dict) and ref.get("message_id"):
        reply_to = str(ref["message_id"])

    created = raw.get("timestamp") or datetime.now(timezone.utc).isoformat()

    return {
        "id": str(raw.get("id") or ""),
        "body": {"contentType": "html", "content": body_html},
        "mentions": mentions,
        "from": {
            "user": {
                "id": author_id,
                "displayName": author_name,
                "userIdentityType": "discordUser",
            }
        },
        "createdDateTime": created,
        "replyToId": reply_to,
        "attachments": attachments,
        "guild_id": str(raw.get("guild_id") or ""),
        "channel_id": str(raw.get("channel_id") or ""),
        "_discord_raw": True,
    }


class DiscordClient:
    """REST client matching the Graph methods the Handler and Poller call.

    Token is held only here. The Muse worker never sees it.
    """

    def __init__(
        self,
        token: str,
        *,
        guild_id: str = "",
        channel_id: str = "",
        timeout: float = 30.0,
        session: requests.Session | None = None,
    ) -> None:
        self.token = token.strip()
        self.guild_id = guild_id
        self.channel_id = channel_id
        self.timeout = timeout
        self.session = session or requests.Session()
        self._me: dict[str, Any] | None = None

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bot {self.token}",
            "User-Agent": "MuseSwarm (https://github.com/Xysuo/Muse_Swarm)",
            "Content-Type": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict | None = None,
        data: Any = None,
        files: Any = None,
        params: dict | None = None,
    ) -> Any:
        url = path if path.startswith("http") else f"{DISCORD_API}{path}"
        headers = self._headers()
        if files is not None:
            headers.pop("Content-Type", None)
        try:
            resp = self.session.request(
                method,
                url,
                headers=headers,
                json=json_body,
                data=data,
                files=files,
                params=params,
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise DiscordError(0, "network", str(exc)) from exc

        if resp.status_code == 401 or resp.status_code == 403:
            raise DiscordAuthError(resp.status_code, "auth", resp.text[:200])
        if resp.status_code == 429:
            retry = float(resp.headers.get("Retry-After") or resp.json().get("retry_after") or 1)
            raise DiscordRateLimitError(retry, resp.text[:200])
        if resp.status_code >= 400:
            raise DiscordClientError(resp.status_code, "client", resp.text[:200])
        if resp.status_code == 204 or not resp.content:
            return {}
        try:
            return resp.json()
        except json.JSONDecodeError:
            return {"text": resp.text}

    def get_me(self) -> dict[str, Any]:
        if self._me is None:
            raw = self._request("GET", "/users/@me")
            self._me = {
                "id": str(raw.get("id") or ""),
                "displayName": str(raw.get("username") or raw.get("global_name") or ""),
                "userPrincipalName": str(raw.get("username") or ""),
            }
        return self._me

    def list_messages(self, team_id: str, channel_id: str, top: int = 20) -> list[dict[str, Any]]:
        # team_id is ignored for Discord; channel_id is the Discord channel.
        raw = self._request(
            "GET",
            f"/channels/{channel_id}/messages",
            params={"limit": min(100, max(1, top))},
        )
        if not isinstance(raw, list):
            return []
        me = self.get_me()
        return [normalize_discord_message(m, self_id=me["id"]) for m in reversed(raw)]

    def list_replies(self, team_id: str, channel_id: str, root_id: str) -> list[dict[str, Any]]:
        # Discord has no nested replies list; return messages that reference root_id.
        messages = self.list_messages(team_id, channel_id, top=100)
        return [m for m in messages if m.get("replyToId") == root_id]

    def get_channel_message(self, team_id: str, channel_id: str, message_id: str) -> dict[str, Any]:
        raw = self._request("GET", f"/channels/{channel_id}/messages/{message_id}")
        return normalize_discord_message(raw)

    def get_reply(self, team_id: str, channel_id: str, root_id: str, reply_id: str) -> dict[str, Any]:
        return self.get_channel_message(team_id, channel_id, reply_id)

    def list_members(self, team_id: str, channel_id: str) -> list[dict[str, str]]:
        """List people the leader can invite as members.

        Discord requires the privileged Server Members Intent to call
        /guilds/{id}/members. Without it the call returns 403. In that case
        we fall back to unique authors of recent channel messages (people who
        have already spoken). Bots are preferred so a multi-Muse swarm invites
        the other Muse bots rather than every human in the server.
        """
        guild = team_id or self.guild_id
        people: list[dict[str, str]] = []
        if guild:
            try:
                raw = self._request("GET", f"/guilds/{guild}/members", params={"limit": 1000})
            except Exception:
                raw = None
            if isinstance(raw, list):
                for item in raw:
                    user = item.get("user") or {}
                    uid = str(user.get("id") or "")
                    if not uid:
                        continue
                    people.append(
                        {
                            "id": uid,
                            "displayName": str(user.get("username") or user.get("global_name") or uid),
                            "bot": bool(user.get("bot")),
                        }
                    )
        if people:
            # Prefer other bots (the other Muses). If none, keep humans.
            bots = [p for p in people if p.get("bot")]
            return bots or people
        # Fallback: authors who have spoken in the channel.
        try:
            messages = self.list_messages(team_id, channel_id, top=100)
        except Exception:
            return []
        seen: dict[str, dict[str, str]] = {}
        for msg in messages:
            author = (msg.get("from") or {}).get("user") or {}
            uid = str(author.get("id") or "")
            if not uid or uid in seen:
                continue
            seen[uid] = {
                "id": uid,
                "displayName": str(author.get("displayName") or uid),
            }
        return list(seen.values())

    def send_message(
        self,
        team_id: str,
        channel_id: str,
        html: str,
        mentions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        content = _html_to_discord(html, mentions)
        body: dict[str, Any] = {"content": content[:2000]}
        allowed = _allowed_mentions(mentions)
        if allowed:
            body["allowed_mentions"] = allowed
        raw = self._request("POST", f"/channels/{channel_id}/messages", json_body=body)
        return normalize_discord_message(raw)

    def send_reply(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        html: str,
        mentions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        content = _html_to_discord(html, mentions)
        body: dict[str, Any] = {
            "content": content[:2000],
            "message_reference": {"message_id": root_id},
        }
        allowed = _allowed_mentions(mentions)
        if allowed:
            body["allowed_mentions"] = allowed
        raw = self._request("POST", f"/channels/{channel_id}/messages", json_body=body)
        return normalize_discord_message(raw)

    def upload_channel_file(
        self,
        team_id: str,
        channel_id: str,
        name: str,
        content: bytes,
        *,
        text: str = "",
    ) -> dict[str, Any]:
        files = {"files[0]": (name, io.BytesIO(content))}
        data = {"payload_json": json.dumps({"content": text[:2000]})}
        raw = self._request(
            "POST",
            f"/channels/{channel_id}/messages",
            data=data,
            files=files,
        )
        return normalize_discord_message(raw)

    def get_files_folder(self, team_id: str, channel_id: str) -> dict[str, Any]:
        return {"id": channel_id, "name": "discord-attachments"}

    def list_joined_teams(self) -> list[dict[str, Any]]:
        raw = self._request("GET", "/users/@me/guilds")
        if not isinstance(raw, list):
            return []
        return [{"id": str(g.get("id") or ""), "displayName": str(g.get("name") or "")} for g in raw]

    def list_channels(self, team_id: str) -> list[dict[str, Any]]:
        raw = self._request("GET", f"/guilds/{team_id}/channels")
        if not isinstance(raw, list):
            return []
        return [
            {"id": str(c.get("id") or ""), "displayName": str(c.get("name") or "")}
            for c in raw
            if c.get("type") in (0, 5)  # text, announcement
        ]


def _html_to_discord(html: str, mentions: list[dict[str, Any]] | None) -> str:
    """Convert the Graph-style HTML body into Discord content.

    <at id="N">label</at> becomes <@user_id> using the mentions array.
    Other HTML tags are stripped. Discord mentions are protected so their
    angle brackets survive the strip.
    """
    import re

    text = html or ""
    by_id: dict[str, str] = {}
    for item in mentions or []:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") if item.get("id") is not None else "")
        user = (item.get("mentioned") or {}).get("user") or {}
        uid = str(user.get("id") or "")
        if mid and uid:
            by_id[mid] = uid
    def repl(match: re.Match) -> str:
        idx = match.group(1)
        uid = by_id.get(idx)
        return f"<@{uid}>" if uid else match.group(0)
    text = re.sub(r'<at\b[^>]*\bid\s*=\s*["\']?(\d+)["\']?[^>]*>.*?</at>', repl, text, flags=re.I | re.S)
    # Protect only Discord-style <@id> mentions, then strip other tags.
    protected: list[str] = []
    def protect(m: re.Match) -> str:
        protected.append(m.group(0))
        return f"\x00MENTION{len(protected)-1}\x00"
    text = re.sub(r"<@!?\d+>", protect, text)
    text = re.sub(r"<[^>]+>", "", text)
    for i, original in enumerate(protected):
        text = text.replace(f"\x00MENTION{i}\x00", original)
    return text.strip()


def _allowed_mentions(mentions: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    users = []
    for item in mentions or []:
        user = (item.get("mentioned") or {}).get("user") or {}
        uid = str(user.get("id") or "")
        if uid:
            users.append(uid)
    if not users:
        return None
    return {"users": users}


class DiscordGateway:
    """Always-on Gateway listener using websockets. Feeds normalized messages to a callback.

    Runs in its own thread. Reconnects on disconnect and resumes the session when
    Discord allows it. Holds the token. Same approach as muse-discord: no discord.py.
    """

    def __init__(
        self,
        client: DiscordClient,
        *,
        on_message: Callable[[dict[str, Any]], None],
        intents: int = DEFAULT_INTENTS,
    ) -> None:
        self.client = client
        self.on_message = on_message
        self.intents = intents
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._self_id: str = ""
        self._session_id: str = ""
        self._seq: int | None = None
        self._acked = True

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="discord-gateway", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)

    def wait_ready(self, timeout: float = 15.0) -> bool:
        return self._ready.wait(timeout)

    def _run(self) -> None:
        try:
            import websockets
        except ImportError as exc:
            logger.error("Discord 模式需要安装 websockets：pip install websockets")
            raise SystemExit("缺少依赖 websockets，请运行 pip install websockets") from exc

        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._gateway_loop(websockets))
        finally:
            loop.close()

    async def _gateway_loop(self, websockets: Any) -> None:
        import json as _json
        backoff = 1.0
        while not self._stop.is_set():
            try:
                proxy = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy") or None
                connect_kwargs = {}
                if proxy:
                    connect_kwargs["proxy"] = proxy
                async with websockets.connect(DISCORD_GATEWAY, **connect_kwargs) as ws:
                    hello = _json.loads(await ws.recv())
                    interval = hello.get("d", {}).get("heartbeat_interval", 41250) / 1000.0
                    if self._session_id and self._seq is not None:
                        payload = {
                            "op": 6,
                            "d": {
                                "token": self.client.token,
                                "session_id": self._session_id,
                                "seq": self._seq,
                            },
                        }
                    else:
                        payload = {
                            "op": 2,
                            "d": {
                                "token": self.client.token,
                                "intents": self.intents,
                                "properties": {
                                    "os": "linux",
                                    "browser": "muse-swarm",
                                    "device": "muse-swarm",
                                },
                            },
                        }
                    await ws.send(_json.dumps(payload))
                    self._acked = True
                    hb_task = asyncio.create_task(self._heartbeat(ws, interval))
                    try:
                        async for raw in ws:
                            if self._stop.is_set():
                                break
                            event = _json.loads(raw)
                            op = event.get("op")
                            seq = event.get("s")
                            if isinstance(seq, int):
                                self._seq = seq
                            if op == 0:
                                self._handle_dispatch(event)
                            elif op == 1:  # gateway requested heartbeat
                                await ws.send(_json.dumps({"op": 1, "d": self._seq}))
                            elif op == 7:  # reconnect
                                logger.info("Discord 要求重连")
                                break
                            elif op == 9:  # invalid session
                                self._session_id = ""
                                self._seq = None
                                logger.warning("Discord 会话失效，将重新 Identify")
                                break
                            elif op == 11:  # heartbeat ACK
                                self._acked = True
                    finally:
                        hb_task.cancel()
                backoff = 1.0
            except Exception as exc:
                if self._stop.is_set():
                    break
                msg = str(exc)
                if "4014" in msg:
                    logger.error("Discord 拒绝特权 intent（4014）。请在 Developer Portal 打开 Message Content Intent 和 Server Members Intent")
                logger.exception("Discord Gateway 断开，%.1f 秒后重连", backoff)
                await asyncio.sleep(backoff)
                backoff = min(60.0, backoff * 2)
        self._ready.clear()

    async def _heartbeat(self, ws: Any, interval: float) -> None:
        import json as _json
        # First heartbeat after a random fraction of the interval.
        await asyncio.sleep(interval * 0.5)
        while not self._stop.is_set():
            if not self._acked:
                logger.warning("Discord 心跳未 ACK，断开重连")
                try:
                    await ws.close()
                except Exception:
                    pass
                return
            self._acked = False
            try:
                await ws.send(_json.dumps({"op": 1, "d": self._seq}))
            except Exception:
                return
            await asyncio.sleep(interval)

    def _handle_dispatch(self, event: dict[str, Any]) -> None:
        name = event.get("t")
        data = event.get("d") or {}
        if name == "READY":
            user = data.get("user") or {}
            self._self_id = str(user.get("id") or "")
            self._session_id = str(data.get("session_id") or "")
            logger.info("Discord Gateway 已连接：%s", user.get("username") or self._self_id)
            self._ready.set()
            return
        if name == "RESUMED":
            logger.info("Discord 会话已恢复")
            self._ready.set()
            return
        if name != "MESSAGE_CREATE":
            return
        author = data.get("author") or {}
        if str(author.get("id") or "") == self._self_id:
            return
        content = str(data.get("content") or "")
        mentions = data.get("mentions") or []
        mentioned = any(str(m.get("id") or "") == self._self_id for m in mentions if isinstance(m, dict))
        if not content and not mentioned:
            logger.info("收到空内容消息 id=%s（可能未开 Message Content Intent，只有 @ 本 bot 的消息才有正文）", data.get("id"))
        normalized = normalize_discord_message(data, self_id=self._self_id)
        try:
            self.on_message(normalized)
        except Exception:
            logger.exception("处理 Discord 消息失败 id=%s", data.get("id"))
