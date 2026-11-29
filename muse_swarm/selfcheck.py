"""Local readiness checks used by scripts/setup.sh."""

from __future__ import annotations

import importlib
import os
import sys
import time
from pathlib import Path
from typing import Any

import requests

from muse_swarm.config import Settings, load_settings
from muse_swarm.secure import prepare_runtime_dirs

HOOK_FRESH_SECONDS = 60
WATCH_HEARTBEAT_NAME = "muse-swarm-watch-heartbeat"

NETWORK_TARGETS = (
    ("login.microsoftonline.com", "https://login.microsoftonline.com/common/v2.0/.well-known/openid-configuration"),
    ("graph.microsoft.com", "https://graph.microsoft.com/v1.0/me"),
)


class CheckResult:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.lines: list[str] = []

    def ok(self, message: str) -> None:
        self.lines.append(f"[通过] {message}")

    def fail(self, message: str) -> None:
        self.lines.append(f"[失败] {message}")
        self.failures.append(message)

    def hint(self, message: str) -> None:
        self.lines.append(f"[提示] {message}")

    def warn(self, message: str) -> None:
        self.lines.append(f"[警告] {message}")


def run_checks(settings: Settings | None = None, *, session: Any = None) -> CheckResult:
    settings = settings or load_settings()
    result = CheckResult()
    _check_python(result)
    _check_imports(result)
    _check_dirs(settings, result)
    _check_network(result, session=session or requests)
    _check_config(settings, result)
    return result


def _check_python(result: CheckResult) -> None:
    version = sys.version.split()[0]
    if sys.version_info >= (3, 9):
        result.ok(f"Python {version}")
    else:
        result.fail(f"Python {version} 低于 3.9")


def _check_imports(result: CheckResult) -> None:
    modules = [
        "msal",
        "requests",
        "muse_swarm",
        "muse_swarm.auth",
        "muse_swarm.graph",
        "muse_swarm.handler",
        "muse_swarm.poller",
    ]
    failed = []
    for name in modules:
        try:
            importlib.import_module(name)
        except Exception as exc:
            failed.append(f"{name} ({exc})")
    if failed:
        result.fail("依赖导入失败：" + "；".join(failed))
    else:
        result.ok("依赖可导入（msal、requests、muse_swarm）")


def _check_dirs(settings: Settings, result: CheckResult) -> None:
    try:
        prepare_runtime_dirs(settings.data_dir)
    except OSError as exc:
        result.fail(f"无法创建运行目录 {settings.data_dir}：{exc}")
        return
    bad = []
    for directory in (
        settings.data_dir,
        settings.data_dir / "data",
        settings.data_dir / "logs",
        settings.data_dir / "state",
    ):
        mode = directory.stat().st_mode & 0o777
        probe = directory / ".write_probe"
        try:
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
        except OSError as exc:
            bad.append(f"{directory} 不可写 ({exc})")
            continue
        if mode != 0o700:
            bad.append(f"{directory} 权限为 {mode:o}，期望 700")
    if bad:
        result.fail("目录检查未通过：" + "；".join(bad))
    else:
        result.ok(f"目录已就绪且权限为 700：{settings.data_dir}")


def _check_network(result: CheckResult, *, session: Any) -> None:
    for name, url in NETWORK_TARGETS:
        try:
            response = session.get(url, timeout=10)
        except Exception as exc:
            result.fail(f"网络不可达 {name}：{exc}")
            continue
        result.ok(f"网络可达 {name}（HTTP {response.status_code}）")


def hook_state_dir() -> Path:
    raw = os.environ.get("MUSE_HOOK_STATE_DIR") or os.environ.get("MUSE_HOOK_STATE") or ""
    if raw.strip():
        return Path(raw).expanduser()
    return Path.home() / "hooks" / "state"


def hook_watch_is_fresh(max_age: float = HOOK_FRESH_SECONDS) -> bool:
    """True when the watch script has touched its heartbeat within ``max_age`` seconds."""
    path = hook_state_dir() / WATCH_HEARTBEAT_NAME
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    return 0 <= age <= max_age


def _check_config(settings: Settings, result: CheckResult) -> None:
    missing = []
    if not settings.client_id:
        missing.append("client_id")
    if not settings.tenant_id:
        missing.append("tenant_id")
    if not settings.channels:
        missing.append("team_id/channel_id")
    if missing:
        result.hint(
            "配置不完整（"
            + ", ".join(missing)
            + "）：请由 Muse 向用户索取缺失的编号并写入 config.json"
            "（或设置 MUSE_* 环境变量）后再 login / start。这不影响环境自检。"
        )
    else:
        result.ok("配置已包含应用、租户和频道")
    if (settings.wake_command or "").strip():
        result.ok("已配置 wake_command（具体命令不打印）")
    elif hook_watch_is_fresh():
        result.ok("Muse hook 最近运行过，新事件会由 hook 叫醒")
    else:
        result.warn(
            "没有 Muse hook，也没有 wake_command，新事件不会自动叫醒 Muse。"
            "任选一种：把 scripts/hooks/muse-swarm-watch.sh 接成大约每 5 秒的 hook；"
            "或设置 wake_command / MUSE_WAKE_COMMAND。"
        )
    cache_parent = settings.token_cache_path.parent
    if cache_parent.is_dir():
        os.chmod(cache_parent, 0o700)
