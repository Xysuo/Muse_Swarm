import json

from muse_swarm.config import load_settings


def test_env_overrides_file(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "client_id": "from-file",
                "tenant_id": "tenant-file",
                "team_id": "team-file",
                "channel_id": "channel-file",
                "poll_interval_seconds": 1,
                "channels": [
                    {"team_id": "team-extra", "channel_id": "channel-extra"},
                ],
                "guard": {"max_replies_per_thread": 3, "max_pingpong": 2, "thread_timeout_seconds": 30},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MUSE_CLIENT_ID", "from-env")
    monkeypatch.setenv("MUSE_TEAM_ID", "team-env")
    monkeypatch.setenv("MUSE_CHANNEL_ID", "channel-env")
    monkeypatch.delenv("MUSE_TENANT_ID", raising=False)
    monkeypatch.delenv("MUSE_POLL_INTERVAL", raising=False)
    monkeypatch.delenv("MUSE_OWNERS", raising=False)
    settings = load_settings(path)
    assert settings.client_id == "from-env"
    assert settings.tenant_id == "tenant-file"
    assert [(item.team_id, item.channel_id) for item in settings.channels] == [("team-env", "channel-env")]
    assert settings.poll_interval_seconds == 2
    assert settings.guard.max_replies_per_thread == 3
    assert "ChannelMessage.Send" in settings.scopes
    assert "ChannelMember.Read.All" in settings.scopes
    assert "offline_access" not in settings.scopes


def test_channels_list_used_when_env_pair_absent(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "client_id": "client",
                "tenant_id": "tenant",
                "channels": [
                    {"team_id": "t1", "channel_id": "c1"},
                    {"team_id": "t2", "channel_id": "c2"},
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("MUSE_TEAM_ID", raising=False)
    monkeypatch.delenv("MUSE_CHANNEL_ID", raising=False)
    monkeypatch.delenv("MUSE_CLIENT_ID", raising=False)
    monkeypatch.delenv("MUSE_TENANT_ID", raising=False)
    monkeypatch.delenv("MUSE_OWNERS", raising=False)
    settings = load_settings(path)
    assert [item.team_id for item in settings.channels] == ["t1", "t2"]
    assert settings.message_page_size == 20
    assert settings.min_request_interval_seconds == 1
    assert settings.owners == ()


def test_owners_and_page_size_are_clamped(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"client_id": "c", "tenant_id": "t", "message_page_size": 5, "owners": ["a", " b "]}),
        encoding="utf-8",
    )
    monkeypatch.delenv("MUSE_OWNERS", raising=False)
    monkeypatch.delenv("MUSE_TEAM_ID", raising=False)
    monkeypatch.delenv("MUSE_CHANNEL_ID", raising=False)
    settings = load_settings(path)
    assert settings.message_page_size == 20
    assert settings.owners == ("a", "b")
    monkeypatch.setenv("MUSE_OWNERS", "owner-1, owner-2")
    assert load_settings(path).owners == ("owner-1", "owner-2")
    path.write_text(json.dumps({"message_page_size": 80}), encoding="utf-8")
    assert load_settings(path).message_page_size == 50


def test_per_channel_owners_wake_and_timeouts(tmp_path, monkeypatch):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "client_id": "c",
                "tenant_id": "t",
                "wake_command": "true",
                "channels": [
                    {"team_id": "t1", "channel_id": "c1", "owners": ["owner-a"]},
                    {"team_id": "t2", "channel_id": "c2"},
                ],
                "guard": {"subtask_timeout_seconds": 30, "task_timeout_seconds": 60},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.delenv("MUSE_TEAM_ID", raising=False)
    monkeypatch.delenv("MUSE_CHANNEL_ID", raising=False)
    monkeypatch.delenv("MUSE_WAKE_COMMAND", raising=False)
    settings = load_settings(path)
    assert settings.channels[0].owners == ("owner-a",)
    assert settings.channels[1].owners == ()
    assert settings.wake_command == "true"
    assert settings.guard.subtask_timeout_seconds == 30
    assert settings.guard.task_timeout_seconds == 60
