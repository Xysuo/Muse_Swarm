"""Discord Gateway runner. Feeds normalized messages into the existing Handler.

Each Muse has its own bot token. The Gateway is the receive path (low latency).
Outbound uses DiscordClient which matches the Graph surface the Handler calls.
"""

from __future__ import annotations

import signal
import sys
import time
from datetime import datetime, timezone
from typing import Any

from muse_swarm.config import Settings
from muse_swarm.discord_client import DiscordClient, DiscordGateway
from muse_swarm.handler import Handler
from muse_swarm.logging_setup import get_logger
from muse_swarm.poller import touch_daemon_heartbeat

logger = get_logger()


class DiscordRunner:
    def __init__(self, settings: Settings, client: DiscordClient, handler: Handler, state: Any) -> None:
        self.settings = settings
        self.client = client
        self.handler = handler
        self.state = state
        self._stop = False
        self._gateway: DiscordGateway | None = None

    def request_stop(self) -> None:
        self._stop = True
        if self._gateway:
            self._gateway.stop()

    def run(self) -> None:
        me = self.client.get_me()
        self.handler.self_id = str(me.get("id") or self.handler.self_id)
        display = me.get("displayName") or self.handler.self_id
        logger.info("Discord 已登录 %s (%s)", display, self.handler.self_id)
        if self.state.data.get("self_id") != self.handler.self_id or self.state.data.get("self_name") != display:
            self.state.data["self_id"] = self.handler.self_id
            self.state.data["self_name"] = display
            self.state.save()

        def on_message(message: dict[str, Any]) -> None:
            channel_id = str(message.get("channel_id") or "")
            # Accept any configured channel. team_id is the guild for Discord.
            guild = str(message.get("guild_id") or self.settings.discord_guild_id or "")
            matched = False
            for ref in self.settings.channels:
                if ref.channel_id == channel_id and (not ref.team_id or ref.team_id == guild):
                    matched = True
                    break
            if not matched and self.settings.channels:
                return
            team_id = guild or (self.settings.channels[0].team_id if self.settings.channels else "")
            try:
                self.handler.handle(message, team_id, channel_id, now=datetime.now(timezone.utc))
            except Exception:
                logger.exception("Discord 消息处理失败 id=%s", message.get("id"))

        self._gateway = DiscordGateway(self.client, on_message=on_message)
        self._gateway.start()
        if not self._gateway.wait_ready(20):
            logger.warning("Discord Gateway 未在 20 秒内就绪，继续等待")

        logger.info("Discord Gateway 运行中，按 Ctrl-C 停止")
        try:
            while not self._stop:
                touch_daemon_heartbeat(self.settings.data_dir)
                time.sleep(5)
        except KeyboardInterrupt:
            pass
        finally:
            if self._gateway:
                self._gateway.stop()
            logger.info("Discord runner 已停止")
