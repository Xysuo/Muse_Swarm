import logging
from datetime import datetime, timedelta, timezone

from muse_swarm import state as state_module
from muse_swarm.state import StateStore

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def test_thread_isolation_and_roundtrip(tmp_path):
    path = tmp_path / "state" / "state.json"
    store = StateStore(path, timeout_seconds=50)
    team_a = store.thread("team-a", "channel-1", "root", NOW)
    team_b = store.thread("team-a", "channel-2", "root", NOW)
    other = store.thread("team-b", "channel-1", "root", NOW)
    team_a["reply_count"] = 4
    store.set_role("team-a", "channel-1", "leader", requester_id="human", requester_name="Alice", now=NOW)
    store.upsert_member("team-a", "channel-1", "bob", "Bob", "invited")
    store.mark_processed("m1", "2026-11-28T12:00:00Z")
    store.save()

    assert team_b["reply_count"] == 0
    assert other["reply_count"] == 0
    assert (path.stat().st_mode & 0o777) == 0o600
    assert (path.parent.stat().st_mode & 0o777) == 0o700

    reloaded = StateStore(path, timeout_seconds=50)
    assert reloaded.thread("team-a", "channel-1", "root", NOW)["reply_count"] == 4
    assert reloaded.thread("team-a", "channel-2", "root", NOW)["reply_count"] == 0
    assert reloaded.role_of("team-a", "channel-1") == "leader"
    assert reloaded.role_of("team-a", "channel-2") is None
    assert reloaded.is_processed("m1") is True
    assert reloaded.member_ids("team-a", "channel-1") == {"bob"}
    assert reloaded.thread("team-a", "channel-1", "root", NOW)["timeout_seconds"] == 50


def test_processed_ids_are_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(state_module, "PROCESSED_CAP", 3)
    store = StateStore(tmp_path / "state.json")
    for number in range(5):
        store.mark_processed(f"id-{number}")
    assert store.is_processed("id-0") is False
    assert store.is_processed("id-4") is True
    assert len(store.data["processed"]) == 3


def test_recent_threads_are_capped_newest_first(tmp_path):
    store = StateStore(tmp_path / "state.json")
    for index in range(12):
        thread = store.thread("team", "channel", f"r{index}", NOW)
        thread["last_activity"] = (NOW - timedelta(minutes=index)).isoformat()
    assert store.recent_thread_ids("team", "channel", NOW, 24, limit=10) == [f"r{index}" for index in range(10)]


def test_fresh_store_stays_in_memory_until_save(tmp_path):
    path = tmp_path / "state.json"
    store = StateStore(path)
    assert path.exists() is False
    assert store.data["schema_version"] == 2
    assert store.data["tasks"] == {}


def test_schema_v1_keeps_roles_threads_and_cursors(tmp_path):
    path = tmp_path / "state.json"
    path.write_text(
        '{"schema_version":1,"channels":{"t":{"c":{"role":"leader","members":[{"id":"a"}]}}},'
        '"threads":{"t":{"c":{"root":{"reply_count":3}}}},'
        '"cursors":{"t":{"c":{"replies":"2026-11-28T00:00:00+00:00"}}},'
        '"processed":[{"id":"m1"}]}',
        encoding="utf-8",
    )
    store = StateStore(path)
    assert store.data["schema_version"] == 2
    assert store.role_of("t", "c") == "leader"
    assert store.member_ids("t", "c") == {"a"}
    assert store.thread("t", "c", "root", NOW)["reply_count"] == 3
    assert store.is_processed("m1") is True
    assert store.data["tasks"] == {}
    assert store.channel("t", "c")["roster"] == []
    assert store.reply_cursor("t", "c") is not None


def test_corrupt_state_is_backed_up(tmp_path, caplog):
    path = tmp_path / "state.json"
    path.write_text("{", encoding="utf-8")
    logging.getLogger("muse_swarm").propagate = True
    caplog.set_level(logging.ERROR, logger="muse_swarm")
    store = StateStore(path)
    assert store.data["channels"] == {}
    assert (tmp_path / "state.json.bad").read_text(encoding="utf-8") == "{"
    assert "损坏" in caplog.text
