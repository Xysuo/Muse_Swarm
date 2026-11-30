"""Load settings from config.json and environment variables.

Environment variables override the file: MUSE_CONFIG, MUSE_CLIENT_ID,
MUSE_TENANT_ID, MUSE_TEAM_ID, MUSE_CHANNEL_ID, MUSE_DATA_DIR, MUSE_POLL_INTERVAL.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]

SCOPES = [
    "User.Read",
    "ChannelMessage.Read.All",
    "ChannelMessage.Send",
    "Channel.ReadBasic.All",
    "Team.ReadBasic.All",
    "TeamMember.Read.All",
    "ChannelMember.Read.All",
]

MIN_POLL_SECONDS = 2


@dataclass
class ChannelRef:
    team_id: str
    channel_id: str
    owners: tuple[str, ...] = ()


@dataclass
class GuardSettings:
    max_replies_per_thread: int = 12
    max_pingpong: int = 4
    pingpong_window_seconds: int = 600
    max_channel_messages: int = 40
    thread_timeout_seconds: int = 7200
    subtask_timeout_seconds: int = 1800
    task_timeout_seconds: int = 7200
    ack_timeout_seconds: int = 300


@dataclass
class Settings:
    client_id: str
    tenant_id: str
    channels: list[ChannelRef]
    platform: str = "teams"
    discord_token: str = ""
    discord_guild_id: str = ""
    poll_interval_seconds: float = 15
    message_page_size: int = 50
    reply_scan_limit: int = 15
    reply_lookback_hours: int = 24
    data_dir: Path = field(default_factory=lambda: PROJECT_ROOT / "var")
    config_path: Path | None = None
    guard: GuardSettings = field(default_factory=GuardSettings)
    graph_base: str = "https://graph.microsoft.com/v1.0"
    authority_host: str = "https://login.microsoftonline.com"
    startup_skew_seconds: int = 120
    owners: tuple[str, ...] = ()
    min_request_interval_seconds: float = 0
    recent_thread_limit: int = 10
    wake_command: str = ""
    replay_lookback_seconds: int = 900

    @property
    def scopes(self) -> list[str]:
        return list(SCOPES)

    @property
    def authority(self) -> str:
        tenant = self.tenant_id or "common"
        return f"{self.authority_host.rstrip('/')}/{tenant}"

    @property
    def token_cache_path(self) -> Path:
        return self.data_dir / "data" / "token_cache.json"

    @property
    def state_path(self) -> Path:
        return self.data_dir / "state" / "state.json"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "logs" / "muse.log"

    @property
    def inbox_dir(self) -> Path:
        return self.data_dir / "inbox"

    def require_app(self) -> None:
        missing = []
        if not self.client_id:
            missing.append("client_id / MUSE_CLIENT_ID")
        if not self.tenant_id:
            missing.append("tenant_id / MUSE_TENANT_ID")
        if missing:
            raise SystemExit(
                "缺少配置："
                + "、".join(missing)
                + "。请编辑 config.json，参见 README 的 Entra 应用注册说明。"
            )

    def require_channels(self) -> None:
        self.require_app()
        if not self.channels:
            raise SystemExit(
                "缺少 team_id / channel_id。登录后可运行 scripts/muse.sh teams 查看编号，"
                "再由 Muse 写入 config.json，或运行 scripts/muse.sh channels add。"
            )


def _positive_int(value: object, default: int, minimum: int = 1) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(minimum, number)


def _non_negative_float(value: object, default: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(0.0, number)


def _clamp_page_size(value: object) -> int:
    return min(50, max(20, _positive_int(value, 20)))


def _owners_from(raw: dict) -> tuple[str, ...]:
    env = os.environ.get("MUSE_OWNERS")
    if env is not None and env.strip():
        return tuple(part.strip() for part in env.split(",") if part.strip())
    found = raw.get("owners") or []
    if not isinstance(found, list):
        return ()
    return tuple(str(item).strip() for item in found if str(item).strip())


def _positive_float(value: object, default: float, minimum: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(minimum, number)


def discover_config_path() -> Path | None:
    override = os.environ.get("MUSE_CONFIG")
    if override:
        return Path(override).expanduser()
    cwd_candidate = Path.cwd() / "config.json"
    if cwd_candidate.is_file():
        return cwd_candidate
    project_candidate = PROJECT_ROOT / "config.json"
    if project_candidate.is_file():
        return project_candidate
    return project_candidate


def load_settings(path: Path | None = None) -> Settings:
    config_path = path or discover_config_path()
    raw: dict = {}
    if config_path is not None and config_path.is_file():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise SystemExit(f"配置文件不是合法 JSON：{config_path} ({exc})") from exc
        if not isinstance(raw, dict):
            raise SystemExit(f"配置文件必须是 JSON 对象：{config_path}")

    guard_raw = raw.get("guard") or {}
    if not isinstance(guard_raw, dict):
        guard_raw = {}
    subtask_timeout = _positive_int(guard_raw.get("subtask_timeout_seconds"), 1800)
    ack_timeout = _positive_int(guard_raw.get("ack_timeout_seconds"), 300)
    if ack_timeout >= subtask_timeout:
        ack_timeout = max(1, subtask_timeout - 1)
    guard = GuardSettings(
        max_replies_per_thread=_positive_int(guard_raw.get("max_replies_per_thread"), 12),
        max_pingpong=_positive_int(guard_raw.get("max_pingpong"), 4),
        pingpong_window_seconds=_positive_int(guard_raw.get("pingpong_window_seconds"), 600),
        max_channel_messages=_positive_int(guard_raw.get("max_channel_messages"), 40),
        thread_timeout_seconds=_positive_int(guard_raw.get("thread_timeout_seconds"), 7200),
        subtask_timeout_seconds=subtask_timeout,
        task_timeout_seconds=_positive_int(guard_raw.get("task_timeout_seconds"), 7200),
        ack_timeout_seconds=ack_timeout,
    )

    data_dir = Path(
        os.environ.get("MUSE_DATA_DIR")
        or raw.get("data_dir")
        or (PROJECT_ROOT / "var")
    ).expanduser()

    channels = _channels_from(raw)
    owners = _owners_from(raw)
    if "MUSE_WAKE_COMMAND" in os.environ:
        wake_command = os.environ.get("MUSE_WAKE_COMMAND") or ""
    else:
        wake_command = str(raw.get("wake_command") or "")
    poll = _positive_float(
        os.environ.get("MUSE_POLL_INTERVAL") or raw.get("poll_interval_seconds"),
        15,
        MIN_POLL_SECONDS,
    )
    platform = (os.environ.get("MUSE_PLATFORM") or raw.get("platform") or "teams").strip().lower()
    if platform not in ("teams", "discord"):
        platform = "teams"
    discord_token = (os.environ.get("MUSE_DISCORD_TOKEN") or raw.get("discord_token") or "").strip()
    discord_guild = (os.environ.get("MUSE_DISCORD_GUILD") or raw.get("discord_guild_id") or "").strip()
    return Settings(
        client_id=(os.environ.get("MUSE_CLIENT_ID") or raw.get("client_id") or "").strip(),
        tenant_id=(os.environ.get("MUSE_TENANT_ID") or raw.get("tenant_id") or "").strip(),
        channels=channels,
        platform=platform,
        discord_token=discord_token,
        discord_guild_id=discord_guild,
        poll_interval_seconds=poll,
        message_page_size=_clamp_page_size(raw.get("message_page_size")),
        reply_scan_limit=_positive_int(raw.get("reply_scan_limit"), 15),
        reply_lookback_hours=_positive_int(raw.get("reply_lookback_hours"), 24),
        data_dir=data_dir,
        config_path=config_path,
        guard=guard,
        owners=owners,
        min_request_interval_seconds=_non_negative_float(raw.get("min_request_interval_seconds"), 1),
        recent_thread_limit=_positive_int(raw.get("recent_thread_limit"), 10),
        wake_command=wake_command.strip(),
    )


def _channels_from(raw: dict) -> list[ChannelRef]:
    found: list[ChannelRef] = []
    extra = raw.get("channels")
    if isinstance(extra, list):
        for item in extra:
            if not isinstance(item, dict):
                continue
            team = str(item.get("team_id") or "").strip()
            channel = str(item.get("channel_id") or "").strip()
            if team and channel:
                found.append(ChannelRef(team, channel, owners=_owner_tuple(item.get("owners"))))
    env_team = (os.environ.get("MUSE_TEAM_ID") or "").strip()
    env_channel = (os.environ.get("MUSE_CHANNEL_ID") or "").strip()
    if env_team and env_channel:
        return [ChannelRef(env_team, env_channel)]
    if found:
        return found
    team = str(raw.get("team_id") or "").strip()
    channel = str(raw.get("channel_id") or "").strip()
    if team and channel:
        return [ChannelRef(team, channel)]
    return []


def _owner_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item).strip() for item in value if str(item).strip())


def _read_config_object(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SystemExit(f"配置文件不是合法 JSON：{path} ({exc})") from exc
    if not isinstance(raw, dict):
        raise SystemExit(f"配置文件必须是 JSON 对象：{path}")
    return raw


def _write_config_object(path: Path, raw: dict) -> None:
    from muse_swarm.secure import secure_write_text

    secure_write_text(path, json.dumps(raw, ensure_ascii=False, indent=2) + "\n")


def _channel_items(raw: dict) -> list[dict]:
    items = raw.get("channels")
    if isinstance(items, list) and any(isinstance(item, dict) and item.get("team_id") and item.get("channel_id") for item in items):
        return [item for item in items if isinstance(item, dict)]
    legacy_team = str(raw.get("team_id") or "").strip()
    legacy_channel = str(raw.get("channel_id") or "").strip()
    if legacy_team and legacy_channel:
        return [{"team_id": legacy_team, "channel_id": legacy_channel}]
    return []


def add_channel(path: Path, team_id: str, channel_id: str, owners: tuple[str, ...] = ()) -> None:
    team_id = team_id.strip()
    channel_id = channel_id.strip()
    if not team_id or not channel_id:
        raise SystemExit("channels add 需要 team_id 和 channel_id")
    raw = _read_config_object(path)
    items = _channel_items(raw)
    kept = [
        item
        for item in items
        if not (str(item.get("team_id") or "") == team_id and str(item.get("channel_id") or "") == channel_id)
    ]
    entry: dict = {"team_id": team_id, "channel_id": channel_id}
    if owners:
        entry["owners"] = list(owners)
    kept.append(entry)
    raw["channels"] = kept
    _write_config_object(path, raw)


def remove_channel(path: Path, team_id: str, channel_id: str) -> bool:
    raw = _read_config_object(path)
    items = _channel_items(raw)
    kept = [
        item
        for item in items
        if not (str(item.get("team_id") or "") == team_id and str(item.get("channel_id") or "") == channel_id)
    ]
    removed = len(kept) != len(items)
    raw["channels"] = kept
    _write_config_object(path, raw)
    return removed
