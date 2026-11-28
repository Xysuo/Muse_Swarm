import msal

import logging

import pytest

from muse_swarm.auth import LoginError, NeedsLogin, Authenticator
from muse_swarm.cli import login
from muse_swarm.config import Settings
from muse_swarm.secure import prepare_runtime_dirs


class MemoryCache(msal.SerializableTokenCache):
    def serialize(self):
        return '{"AccessToken":{"k":{"secret":"SECRET_TOKEN"}}}'


class FakeApp:
    def __init__(self, cache):
        self.cache = cache

    def initiate_device_flow(self, scopes):
        assert "ChannelMessage.Send" in scopes
        assert "offline_access" not in scopes
        return {
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://login.microsoftonline.com/device",
            "message": "请打开 https://login.microsoftonline.com/device 并输入代码 ABCD-EFGH",
            "device_code": "SHOULD_NOT_PRINT",
        }

    def acquire_token_by_device_flow(self, flow):
        assert flow["user_code"] == "ABCD-EFGH"
        self.cache.has_state_changed = True
        return {"access_token": "SECRET_TOKEN", "token_type": "Bearer"}


def test_authority_failure_is_a_short_error(tmp_path):
    settings = Settings(client_id="client", tenant_id="not-a-tenant", channels=[], data_dir=tmp_path / "var")

    def factory(_cache):
        raise ValueError("Unable to get authority configuration for https://login.microsoftonline.com/not-a-tenant")

    try:
        Authenticator(settings, app_factory=factory)
    except LoginError as exc:
        text = str(exc)
        assert "tenant_id" in text
        assert "Unable to get authority" not in text
        return
    raise AssertionError("expected LoginError")


def test_device_login_prints_code_not_secrets(tmp_path, capsys):
    settings = Settings(client_id="client", tenant_id="tenant", channels=[], data_dir=tmp_path / "var")
    prepare_runtime_dirs(settings.data_dir)
    authenticator = Authenticator(
        settings,
        app_factory=lambda cache: FakeApp(cache),
        cache=MemoryCache(),
    )
    authenticator.login_device_code()
    captured = capsys.readouterr()
    assert "ABCD-EFGH" in captured.out
    assert "https://login.microsoftonline.com/device" in captured.out
    assert "SECRET_TOKEN" not in captured.out
    assert "SECRET_TOKEN" not in captured.err
    assert "SHOULD_NOT_PRINT" not in captured.out
    assert "SHOULD_NOT_PRINT" not in captured.err
    cache = settings.token_cache_path
    assert cache.is_file()
    assert (cache.stat().st_mode & 0o777) == 0o600
    assert (cache.parent.stat().st_mode & 0o777) == 0o700
    assert "SECRET_TOKEN" not in captured.out


def test_login_command_checks_me_without_printing_token(monkeypatch, capsys, tmp_path):
    settings = Settings(client_id="client", tenant_id="tenant", channels=[], data_dir=tmp_path / "var")

    class Auth:
        def __init__(self, settings, **kwargs):
            self.settings = settings

        def login_device_code(self):
            print("验证码: ABCD-EFGH")
            return {"access_token": "SECRET_TOKEN"}

    class Graph:
        def __init__(self, base_url, token_provider):
            self.token_provider = token_provider

        def get_me(self):
            return {"id": "user-1", "displayName": "Muse", "userPrincipalName": "muse@contoso.com"}

    monkeypatch.setattr("muse_swarm.cli.load_settings", lambda: settings)
    monkeypatch.setattr("muse_swarm.cli.Authenticator", Auth)
    monkeypatch.setattr("muse_swarm.cli.GraphClient", Graph)
    monkeypatch.setattr("muse_swarm.cli.prepare_runtime_dirs", lambda path: None)
    monkeypatch.setattr("muse_swarm.cli.configure_logging", lambda path: None)
    assert login() == 0
    output = capsys.readouterr().out
    assert "验活成功：Muse <muse@contoso.com> (user-1)" in output
    assert "SECRET_TOKEN" not in output


def test_persist_skips_unchanged_cache(tmp_path):
    settings = Settings(client_id="client", tenant_id="tenant", channels=[], data_dir=tmp_path / "var")
    prepare_runtime_dirs(settings.data_dir)
    cache = MemoryCache()
    authenticator = Authenticator(settings, app_factory=lambda item: FakeApp(item), cache=cache)
    cache.has_state_changed = False
    authenticator.persist()
    assert not settings.token_cache_path.exists()
    cache.has_state_changed = True
    authenticator.persist()
    assert settings.token_cache_path.is_file()
    settings.token_cache_path.write_text("SENTINEL", encoding="utf-8")
    authenticator.persist()
    assert settings.token_cache_path.read_text(encoding="utf-8") == "SENTINEL"


def test_silent_failure_reports_msal_code(tmp_path, caplog):
    settings = Settings(client_id="client", tenant_id="tenant", channels=[], data_dir=tmp_path / "var")

    class SilentApp:
        def get_accounts(self):
            return [{"username": "a"}]

        def acquire_token_silent(self, scopes, account=None, force_refresh=False):
            return {"error": "invalid_grant", "error_description": "refresh token expired"}

    authenticator = Authenticator(settings, app_factory=lambda _cache: SilentApp(), cache=MemoryCache())
    logging.getLogger("muse_swarm").propagate = True
    caplog.set_level(logging.WARNING, logger="muse_swarm")
    with pytest.raises(NeedsLogin) as caught:
        authenticator.access_token()
    assert "invalid_grant" in str(caught.value)
    assert "invalid_grant" in caplog.text
