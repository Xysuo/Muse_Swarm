from datetime import datetime, timezone

from muse_swarm import texts
from muse_swarm.config import ChannelRef, GuardSettings, Settings
from muse_swarm.handler import Handler
from muse_swarm.poller import Poller, backoff_seconds, select_pending
from muse_swarm.graph import RateLimitError, ServerError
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
