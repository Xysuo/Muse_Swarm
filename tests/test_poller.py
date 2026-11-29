from datetime import datetime, timezone

from muse_swarm import texts
from muse_swarm.config import ChannelRef, GuardSettings, Settings
from muse_swarm.handler import Handler
from muse_swarm.auth import NeedsLogin
from muse_swarm.poller import Poller, backoff_seconds, poll_delay, select_pending
from muse_swarm.graph import ClientError, RateLimitError, ServerError, TransientError
from muse_swarm.state import StateStore
from tests.fakes import FakeGraph, mention, message

NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def test_select_pending_orders_and_skips_old_and_seen():
    messages = [
        message("b", "human", "Alice", "hi", created="2026-11-28T12:00:02Z"),
        message("a", "human", "Alice", "hi", created="2026-11-28T12:00:01Z"),
        message("old", "human", "Alice", "hi", created="2026-11-27T12:00:00Z"),
        message("a", "human", "Alice", "hi", created="2026-11-28T12:00:01Z"),
    ]
    pending = select_pending(
        messages,
        processed={"seen"},
        ignore_before=datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc),
    )
    assert [item["id"] for item in pending] == ["a", "b"]


def test_poll_once_dedups_and_sees_replies(tmp_path):
    graph = FakeGraph(
        members=[
            {"id": "muse-1", "displayName": "Muse", "userIdentityType": "aadUser"},
            {"id": "human", "displayName": "Alice", "userIdentityType": "aadUser"},
            {"id": "muse-2", "displayName": "Bob", "userIdentityType": "aadUser"},
        ]
    )
    root = message(
        "root",
        "human",
        "Alice",
        "<p><at id=\"0\">Muse</at> 在本频道担任组长</p>",
        [mention("muse-1", "Muse")],
        created="2026-11-28T12:00:00Z",
    )
    graph.messages = [root]
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    state = StateStore(settings.state_path)
    handler = Handler(graph=graph, state=state, self_id="muse-1", guard=settings.guard)
    poller = Poller(settings, graph, handler, state)
    assert poller.poll_once(now=NOW) == 1
    assert len(graph.sent) == 1
    graph.replies["root"] = [
        message(
            "reply",
            "muse-2",
            "Bob",
            "<p>我已认领本频道组员身份。</p>",
            [mention("muse-1", "Muse")],
            reply_to="root",
            created="2026-11-28T12:00:08Z",
        )
    ]
    assert poller.poll_once(now=NOW) == 1
    assert len(graph.sent) == 1
    assert state.channel("team", "channel")["members"][0]["status"] == "confirmed"
    assert poller.poll_once(now=NOW) == 0
    assert (tmp_path / "daemon-heartbeat").is_file()


def test_run_announces_ready_before_polling(tmp_path, capsys, monkeypatch):
    graph = FakeGraph()
    graph.get_me = lambda: {"id": "muse-1", "displayName": "Muse"}
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path,
        guard=GuardSettings(),
        poll_interval_seconds=30,
    )
    state = StateStore(settings.state_path)
    handler = Handler(graph=graph, state=state, self_id="", guard=settings.guard)
    poller = Poller(settings, graph, handler, state)
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)

    def sleeper(_seconds):
        poller.stop()

    assert poller.run(sleeper=sleeper) == 0
    assert handler.self_id == "muse-1"
    assert texts.READY_MESSAGE in capsys.readouterr().out
    assert state.ignore_before() is not None


def test_backoff_respects_retry_after_and_grows_for_5xx():
    assert backoff_seconds(RateLimitError(9), 3) == 9
    assert backoff_seconds(ServerError(503, "x", "y"), 0) == 1
    assert backoff_seconds(ServerError(503, "x", "y"), 3) == 8


def test_poll_delay_adds_jitter_without_going_below_the_interval():
    assert poll_delay(15, 0) == 15
    assert poll_delay(15, 1) == 15 + 3


def test_ready_waits_for_each_channel_and_403_exits(tmp_path, capsys, monkeypatch):
    graph = FakeGraph()
    graph.get_me = lambda: {"id": "muse-1", "displayName": "Muse"}

    def denied(*_args, **_kwargs):
        raise ClientError(403, "ErrorAccessDenied", "no consent")

    graph.list_messages = denied
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    state = StateStore(settings.state_path)
    handler = Handler(graph=graph, state=state, self_id="", guard=settings.guard)
    poller = Poller(settings, graph, handler, state)
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)
    assert poller.run(sleeper=lambda _seconds: None) == 1
    captured = capsys.readouterr()
    assert texts.READY_MESSAGE not in captured.out
    assert "无法读取频道消息" in captured.err


def test_needs_login_exits_without_ready(tmp_path, capsys, monkeypatch):
    graph = FakeGraph()

    def get_me():
        raise NeedsLogin("尚未登录或登录已失效，请先运行 scripts/muse.sh login", code="invalid_grant")

    graph.get_me = get_me
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    poller = Poller(settings, graph, Handler(graph=graph, state=StateStore(settings.state_path), self_id=""), StateStore(settings.state_path))
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)
    assert poller.run(sleeper=lambda _seconds: None) == 1
    captured = capsys.readouterr()
    assert texts.READY_MESSAGE not in captured.out
    assert "login" in captured.err


def test_get_me_retries_transient_errors(tmp_path, capsys, monkeypatch):
    graph = FakeGraph()
    calls = {"n": 0}

    def get_me():
        calls["n"] += 1
        if calls["n"] < 3:
            raise TransientError("down")
        return {"id": "muse-1", "displayName": "Muse"}

    graph.get_me = get_me
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path,
        guard=GuardSettings(),
        poll_interval_seconds=30,
    )
    poller = Poller(settings, graph, Handler(graph=graph, state=StateStore(settings.state_path), self_id=""), StateStore(settings.state_path))
    monkeypatch.setattr("muse_swarm.poller.signal.signal", lambda *_args, **_kwargs: None)

    def sleeper(_seconds):
        if calls["n"] >= 3:
            poller.stop()

    assert poller.run(sleeper=sleeper) == 0
    assert calls["n"] == 3
    assert texts.READY_MESSAGE in capsys.readouterr().out


def test_reply_scan_follows_the_lookback_window_not_last_modified(tmp_path):
    graph = FakeGraph()
    calls = []

    def list_replies(_team, _channel, root_id):
        calls.append(root_id)
        return []

    graph.list_replies = list_replies
    ancient = message("ancient", "human", "Alice", "hi", created="2026-11-20T10:00:00Z")
    ancient["lastModifiedDateTime"] = "2026-11-28T13:30:00Z"
    quiet = message("quiet", "human", "Alice", "hi", created="2026-11-28T10:00:00Z")
    quiet["lastModifiedDateTime"] = "2026-11-28T10:00:00Z"
    graph.messages = [ancient, quiet]
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    state = StateStore(settings.state_path)
    state.set_reply_cursor("team", "channel", datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc))
    state.save()
    poller = Poller(settings, graph, Handler(graph=graph, state=state, self_id="muse-1"), state)
    poller.poll_once(now=NOW)
    assert calls == ["quiet"]


def test_rate_limit_does_not_reload_saved_role(tmp_path):
    graph = FakeGraph()
    graph.messages = [message("m1", "human", "Alice", "hi")]
    settings = Settings(
        client_id="client",
        tenant_id="tenant",
        channels=[ChannelRef("team", "channel")],
        data_dir=tmp_path,
        guard=GuardSettings(),
    )
    state = StateStore(settings.state_path)
    handler = Handler(graph=graph, state=state, self_id="muse-1")

    def handle(_message, team_id, channel_id, now=None):
        state.set_role(team_id, channel_id, "leader", now=now)
        state.save()
        state.channel(team_id, channel_id)["role"] = "member"
        raise RateLimitError(2)

    handler.handle = handle
    poller = Poller(settings, graph, handler, state)
    try:
        poller.poll_once(now=NOW)
        raise AssertionError("expected RateLimitError")
    except RateLimitError:
        pass
    assert state.role_of("team", "channel") == "member"
    assert StateStore(state.path).role_of("team", "channel") == "leader"
