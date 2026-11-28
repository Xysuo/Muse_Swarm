"""Device-code login and silent refresh. Tokens stay in a mode-600 cache."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

import msal

from muse_swarm.config import Settings
from muse_swarm.logging_setup import get_logger
from muse_swarm.secure import secure_write_text

logger = get_logger()


class AuthError(Exception):
    pass


class NeedsLogin(AuthError):
    pass


class Authenticator:
    def __init__(
        self,
        settings: Settings,
        *,
        app_factory: Callable[[msal.SerializableTokenCache], Any] | None = None,
        cache: msal.SerializableTokenCache | None = None,
    ) -> None:
        self.settings = settings
        self.cache = cache or msal.SerializableTokenCache()
        self.cache_path = settings.token_cache_path
        self._load_cache()
        factory = app_factory or self._default_app
        try:
            self.app = factory(self.cache)
        except AuthError:
            raise
        except Exception as exc:
            raise AuthError(
                "无法初始化登录。请检查 tenant_id 是否为 Entra 目录（租户）ID，"
                "并确认本机可以访问 login.microsoftonline.com。"
            ) from exc

    def _default_app(self, cache: msal.SerializableTokenCache) -> msal.PublicClientApplication:
        return msal.PublicClientApplication(
            self.settings.client_id,
            authority=self.settings.authority,
            token_cache=cache,
        )

    def _load_cache(self) -> None:
        if self.cache_path.is_file():
            self.cache.deserialize(self.cache_path.read_text(encoding="utf-8"))

    def persist(self) -> None:
        payload = self.cache.serialize()
        if not payload or payload.strip() in ("", "{}"):
            return
        secure_write_text(self.cache_path, payload)
        logger.info("令牌缓存已保存到 %s（权限 600）", self.cache_path)

    def access_token(self, *, force_refresh: bool = False) -> str:
        result = self._silent(force_refresh=force_refresh)
        if not result or "access_token" not in result:
            raise NeedsLogin("尚未登录或登录已失效，请先运行 scripts/muse.sh login")
        self.persist()
        return str(result["access_token"])

    def login_device_code(self) -> dict[str, Any]:
        """Print the one-time code and URI, then store the cache. Never prints tokens."""
        self.settings.require_app()
        flow = self.app.initiate_device_flow(scopes=self.settings.scopes)
        if "user_code" not in flow:
            description = flow.get("error_description") or flow.get("error") or "未知错误"
            raise AuthError(f"无法发起设备码登录：{description}")
        user_code = str(flow.get("user_code") or "")
        verification = str(flow.get("verification_uri") or flow.get("verification_url") or "")
        message = str(flow.get("message") or "")
        print(message)
        print(f"验证码: {user_code}")
        print(f"链接: {verification}")
        result = self.app.acquire_token_by_device_flow(flow)
        if not result or "access_token" not in result:
            description = (result or {}).get("error_description") or (result or {}).get("error") or "未知错误"
            raise AuthError(f"设备码登录失败：{description}")
        self.persist()
        return result

    def _silent(self, *, force_refresh: bool) -> dict[str, Any] | None:
        accounts = self.app.get_accounts()
        if not accounts:
            return None
        result = self.app.acquire_token_silent(
            self.settings.scopes,
            account=accounts[0],
            force_refresh=force_refresh,
        )
        return result
