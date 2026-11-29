"""Daemon survival, cursor durability, state merges, and manual backfill."""

from __future__ import annotations

import json
import logging
import signal
import threading
from datetime import datetime, timedelta, timezone

from muse_swarm.auth import NeedsLogin
from muse_swarm.config import ChannelRef, GuardSettings, Settings
from muse_swarm.graph import ClientError, GraphAuthError, ServerError
from muse_swarm.handler import Handler
from muse_swarm.inbox import Inbox
from muse_swarm.poller import Poller
from muse_swarm.state import StateStore
from tests.fakes import FakeGraph, mention, message
from tests.test_cli import _use_runtime, main

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
TEAM = "team"
CHANNEL = "channel"


def _settings(tmp_path, **kwargs) -> Settings:
    values = dict(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef(TEAM, CHANNEL)],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    values.update(kwargs)
    return Settings(**values)


def _poller(tmp_path, graph, *, role: str | None = None):
    settings = _settings(tmp_path)
    state = StateStore(settings.state_path)
    if role:
        state.set_role(TEAM, CHANNEL, role)
        state.save()
    handler = Handler(graph=graph, state=state, self_id="muse-1", guard=settings.guard)
    return Poller(settings, graph, handler, state), state


def _assign(message_id: str = "assign-1", task: str = "1795919197385") -> dict:
    return message(
        message_id,
        "leader-1",
        "Leader",
        f'<p><at id="0">Muse</at> [[muse kind=assign task={task} sub=s1 role=researcher leader=leader-1]]</p>',
        [mention("muse-1", "Muse")],
        reply_to="root",
        created="2026-11-28T11:50:00Z",
    )


def _capture(caplog):
    logging.getLogger("muse_swarm").propagate = True
    caplog.set_level(logging.INFO)


def test_unexpected_poll_error_logs_the_stack_and_exits(tmp_path, caplog, monkeypatch):
    _capture(caplog)
    graph = FakeGraph()
    graph.get_me = lambda: {"id": "muse-1", "displayName": "Muse"}

    def list_messages(*_args, **kwargs):
        if kwargs.get("top") == 1:
            return []
        raise RuntimeError("boom-stack")

    graph.list_messages = list_messages
    poller, _state = _poller(tmp_path, graph)
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)
    assert poller.run(sleeper=lambda _seconds: None) == 1
    assert "守护进程异常退出" in caplog.text
    assert "boom-stack" in caplog.text
    assert any(record.exc_info and record.exc_info[0] is RuntimeError for record in caplog.records)


def test_one_round_of_graph_errors_retries(tmp_path, monkeypatch):
    graph = FakeGraph()
    graph.get_me = lambda: {"id": "muse-1", "displayName": "Muse"}
    calls = {"n": 0}

    def list_messages(*_args, **kwargs):
        if kwargs.get("top") == 1:
            return []
        calls["n"] += 1
        if calls["n"] == 1:
            raise ServerError(503, "server", "unavailable")
        if calls["n"] == 2:
            raise GraphAuthError(401, "InvalidAuthenticationToken", "refresh failed")
        return []

    graph.list_messages = list_messages
    poller, _state = _poller(tmp_path, graph)
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)

    def sleeper(_seconds):
        if calls["n"] >= 3:
            poller.stop()

    assert poller.run(sleeper=sleeper) == 0
    assert calls["n"] >= 3


def test_login_loss_during_polling_retries(tmp_path, monkeypatch):
    graph = FakeGraph()
    graph.get_me = lambda: {"id": "muse-1", "displayName": "Muse"}
    calls = {"n": 0}

    def list_messages(*_args, **kwargs):
        if kwargs.get("top") == 1:
            return []
        calls["n"] += 1
        if calls["n"] == 1:
            raise NeedsLogin("refresh failed")
        return []

    graph.list_messages = list_messages
    poller, _state = _poller(tmp_path, graph)
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)

    def sleeper(_seconds):
        if calls["n"] >= 2:
            poller.stop()

    assert poller.run(sleeper=sleeper) == 0
    assert calls["n"] >= 2


def test_signal_logs_a_line_and_stops(tmp_path, caplog):
    _capture(caplog)
    graph = FakeGraph()
    graph.get_me = lambda: {"id": "muse-1", "displayName": "Muse"}
    poller, _state = _poller(tmp_path, graph)
    previous = signal.getsignal(signal.SIGTERM)
    try:
        def sleeper(_seconds):
            signal.getsignal(signal.SIGTERM)(signal.SIGTERM, None)

        assert poller.run(sleeper=sleeper) == 0
    finally:
        signal.signal(signal.SIGTERM, previous)
    assert "收到信号" in caplog.text
    assert "守护进程因信号" in caplog.text


def test_thread_exception_is_logged_and_requests_exit(tmp_path, caplog, monkeypatch):
    _capture(caplog)
    graph = FakeGraph()
    graph.get_me = lambda: {"id": "muse-1", "displayName": "Muse"}
    poller, _state = _poller(tmp_path, graph)
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)
    exited = {}
    monkeypatch.setattr("muse_swarm.poller.os._exit", lambda code: exited.setdefault("code", code))

    def sleeper(_seconds):
        def boom():
            raise RuntimeError("thread-boom")

        worker = threading.Thread(target=boom)
        worker.start()
        worker.join()
        poller.stop()

    assert poller.run(sleeper=sleeper) == 0
    assert exited["code"] == 1
    assert "线程异常" in caplog.text
    assert "thread-boom" in caplog.text


def test_reply_cursor_moves_only_after_the_assign_is_stored(tmp_path):
    graph = FakeGraph()
    root = message("root", "human", "Alice", "context", created="2026-11-28T12:30:00Z")
    root["lastModifiedDateTime"] = "2026-11-28T12:30:00Z"
    graph.messages = [root]
    reply = _assign()
    reply["createdDateTime"] = "2026-11-28T12:30:00Z"
    calls = {"n": 0}

    def list_replies(*_args):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ClientError(400, "temporarilyUnavailable", "try again")
        return [reply]

    graph.list_replies = list_replies
    poller, state = _poller(tmp_path, graph, role="researcher")
    cursors: list = []
    real = poller.handler.handle

    def wrapped(item, team_id, channel_id, now=None):
        cursors.append(state.reply_cursor(team_id, channel_id))
        return real(item, team_id, channel_id, now=now)

    poller.handler.handle = wrapped
    poller.poll_once(now=NOW)
    assert state.reply_cursor(TEAM, CHANNEL) is None
    assert state.get_task(TEAM, CHANNEL, "1795919197385") is None
    assert cursors and cursors[0] is None

    poller.poll_once(now=NOW)
    task = state.get_task(TEAM, CHANNEL, "1795919197385")
    assert task is not None
    assert task["subtasks"][0]["assignee_id"] == "muse-1"
    assert task["subtasks"][0]["status"] == "assigned"
    stored = {
        json.loads(path.read_text(encoding="utf-8"))["id"]
        for path in (tmp_path / "inbox").rglob("*.json")
    }
    assert "assign-1" in stored
    assert state.reply_cursor(TEAM, CHANNEL) == datetime(2026, 11, 28, 12, 30, tzinfo=timezone.utc)
    assert cursors[-1] is None


def test_replay_backfills_behind_the_cursor_once(tmp_path):
    graph = FakeGraph()
    root = message("root", "human", "Alice", "context", created="2026-11-28T11:50:00Z")
    root["lastModifiedDateTime"] = "2026-11-28T11:50:00Z"
    graph.messages = [root]
    graph.replies["root"] = [_assign()]
    poller, state = _poller(tmp_path, graph, role="researcher")
    state.set_reply_cursor(TEAM, CHANNEL, NOW)
    state.data["ignore_before"] = NOW.isoformat()
    state.save()

    poller.poll_once(now=NOW)
    assert state.get_task(TEAM, CHANNEL, "1795919197385") is None

    assert poller.poll_once(now=NOW, replay_seconds=900) >= 1
    task = state.get_task(TEAM, CHANNEL, "1795919197385")
    assert task is not None
    assert task["subtasks"][0]["id"] == "s1"
    assert len(list((tmp_path / "inbox").rglob("*.json"))) == 1

    poller.poll_once(now=NOW, replay_seconds=900)
    assert len(list((tmp_path / "inbox").rglob("*.json"))) == 1
    assert state.is_processed("assign-1")


def test_scan_limit_does_not_jump_over_an_unscanned_root(tmp_path):
    graph = FakeGraph()
    calls: list[str] = []

    def list_replies(_team, _channel, root_id):
        calls.append(root_id)
        return []

    graph.list_replies = list_replies
    early = message("early", "human", "Alice", "hi", created="2026-11-28T12:10:00Z")
    early["lastModifiedDateTime"] = "2026-11-28T12:10:00Z"
    late = message("late", "human", "Alice", "hi", created="2026-11-28T12:20:00Z")
    late["lastModifiedDateTime"] = "2026-11-28T12:20:00Z"
    graph.messages = [late, early]
    settings = _settings(tmp_path, reply_scan_limit=1)
    state = StateStore(settings.state_path)
    state.set_reply_cursor(TEAM, CHANNEL, NOW)
    state.save()

    class Remember:
        def handle(self, item, _team, _channel, now=None):
            state.mark_processed(str(item.get("id") or ""))
            state.save()
            return "ok"

    poller = Poller(settings, graph, Remember(), state)
    poller.poll_once(now=NOW)
    assert calls == ["early"]
    assert state.reply_cursor(TEAM, CHANNEL) == datetime(2026, 11, 28, 12, 10, tzinfo=timezone.utc)
    calls.clear()
    poller.poll_once(now=NOW)
    assert calls == ["late"]


def test_ignore_before_rewinds_a_floor_that_starts_at_now(tmp_path):
    state = StateStore(tmp_path / "state.json")
    state.data["ignore_before"] = NOW.isoformat()
    state.save()
    state.ensure_ignore_before(NOW, 900)
    assert state.ignore_before() == NOW - timedelta(seconds=900)
    older = NOW - timedelta(hours=3)
    state.data["ignore_before"] = older.isoformat()
    state.save()
    state.ensure_ignore_before(NOW, 900)
    assert state.ignore_before() == older


def test_daemon_save_keeps_cli_role_and_closed_task(tmp_path):
    path = tmp_path / "state.json"
    daemon = StateStore(path)
    daemon.set_role(TEAM, CHANNEL, "member")
    daemon.put_task(
        TEAM,
        CHANNEL,
        {"id": "task-1", "status": "open", "root_id": "root", "subtasks": []},
    )
    daemon.save()

    cli = StateStore(path)
    cli.set_role(TEAM, CHANNEL, "developer")
    task = cli.get_task(TEAM, CHANNEL, "task-1")
    assert task is not None
    task["status"] = "closed"
    cli.save()

    daemon.mark_processed("event-9")
    daemon.save()

    reloaded = StateStore(path)
    assert reloaded.role_of(TEAM, CHANNEL) == "developer"
    assert reloaded.get_task(TEAM, CHANNEL, "task-1")["status"] == "closed"
    assert reloaded.is_processed("event-9")
    assert path.with_name("state.json.lock").is_file()


def test_concurrent_saves_keep_a_valid_file(tmp_path):
    path = tmp_path / "state.json"
    initial = StateStore(path)
    initial.data["counters"] = {}
    initial.save()
    errors: list[BaseException] = []

    def writer(key: str) -> None:
        local = StateStore(path)
        try:
            for value in range(20):
                local.data.setdefault("counters", {})[key] = value
                local.save()
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(key,)) for key in ("a", "b")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert set(saved["counters"]) == {"a", "b"}
    assert saved["counters"]["a"] == 19
    assert saved["counters"]["b"] == 19


def test_ack_only_marks_the_named_event(tmp_path):
    inbox = Inbox(tmp_path / "inbox")
    inbox.write({"id": "e1", "team_id": "t", "channel_id": "c", "kind": "mention"})
    inbox.write({"id": "e2", "team_id": "t", "channel_id": "c", "kind": "assignment"})
    assert inbox.ack("e1") is True
    stored = {item["id"]: item["acked"] for item in inbox.list_events(include_acked=True)}
    assert stored == {"e1": True, "e2": False}
    assert [item["id"] for item in inbox.list_events()] == ["e2"]


def test_resync_backfills_once(tmp_path, monkeypatch, capsys):
    graph = _use_runtime(monkeypatch, tmp_path)
    created = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    item = message(
        "backfill-1",
        "human",
        "Alice",
        '<p><at id="0">组长</at> 看一下</p>',
        [mention("muse-leader", "组长")],
        created=created,
    )
    item["lastModifiedDateTime"] = created
    graph.messages = [item]
    assert main(["resync", "--since", "30m"]) == 0
    first = capsys.readouterr().out
    assert "已补读" in first
    assert main(["resync", "--since", "30m"]) == 0
    files = list((tmp_path / "var" / "inbox").rglob("*.json"))
    assert len(files) == 1
    assert json.loads(files[0].read_text(encoding="utf-8"))["id"] == "backfill-1"
