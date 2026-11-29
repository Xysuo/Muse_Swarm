from datetime import datetime, timezone

from muse_swarm.graph import (
    GraphAuthError,
    ClientError,
    GraphClient,
    RateLimitError,
    parse_retry_after,
)


class FakeResponse:
    def __init__(self, status, payload=None, headers=None, text=""):
        self.status_code = status
        self.headers = headers or {}
        self._payload = {} if payload is None else payload
        self.text = text or ""
        if payload is not None and not text:
            self.text = str(payload)
        self.content = b"" if status == 204 else self.text.encode()

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get("headers") or {}))
        if not self.responses:
            raise AssertionError("unexpected request")
        return self.responses.pop(0)


def client(responses, sleeps, tokens):
    session = FakeSession(responses)

    def provider(force_refresh=False):
        tokens.append(force_refresh)
        return "TOKEN-VALUE"

    return GraphClient(
        "https://graph.microsoft.com/v1.0",
        provider,
        session=session,
        sleeper=sleeps.append,
        max_attempts=5,
    ), session


def test_retries_429_using_retry_after():
    sleeps = []
    tokens = []
    graph, session = client(
        [FakeResponse(429, headers={"Retry-After": "3"}), FakeResponse(200, {"value": []})],
        sleeps,
        tokens,
    )
    assert graph.list_messages("team", "channel") == []
    assert sleeps == [3.0]
    assert "TOKEN-VALUE" not in "".join(str(call) for call in session.calls).replace(
        "Bearer TOKEN-VALUE", ""
    )


def test_retries_5xx_with_backoff_and_refreshes_once_on_401():
    sleeps = []
    graph, _session = client(
        [
            FakeResponse(500, {"error": {"code": "x", "message": "down"}}),
            FakeResponse(500, {"error": {"code": "x", "message": "down"}}),
            FakeResponse(200, {"id": "me"}),
        ],
        sleeps,
        [],
    )
    assert graph.get_me()["id"] == "me"
    assert sleeps == [1, 2]

    sleeps.clear()
    tokens = []
    graph, _session = client(
        [FakeResponse(401, {"error": {"code": "InvalidAuthenticationToken", "message": "expired"}}), FakeResponse(200, {"id": "me"})],
        sleeps,
        tokens,
    )
    assert graph.get_me()["id"] == "me"
    assert tokens == [False, True]


def test_client_error_does_not_retry_and_auth_failure_stops():
    sleeps = []
    graph, session = client(
        [FakeResponse(400, {"error": {"code": "BadRequest", "message": "bad mention"}})],
        sleeps,
        [],
    )
    try:
        graph.get_me()
        raise AssertionError("expected ClientError")
    except ClientError as exc:
        assert exc.status == 400
    assert sleeps == []
    assert len(session.calls) == 1

    graph, _session = client(
        [
            FakeResponse(401, {"error": {"code": "InvalidAuthenticationToken", "message": "nope"}}),
            FakeResponse(401, {"error": {"code": "InvalidAuthenticationToken", "message": "still"}}),
        ],
        [],
        [],
    )
    try:
        graph.get_me()
        raise AssertionError("expected GraphAuthError")
    except GraphAuthError as exc:
        assert exc.status == 401


def test_retry_after_http_date_and_cap():
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    assert parse_retry_after("12", default=1) == 12
    assert parse_retry_after("Sun, 28 Nov 2026 12:00:05 GMT", default=1, now=now) == 5
    sleeps = []
    graph, _session = client(
        [FakeResponse(429, headers={"Retry-After": "5000"}), FakeResponse(200, {})],
        sleeps,
        [],
    )
    graph.get_me()
    assert sleeps == [900]


def test_rate_limit_eventually_raises():
    responses = [FakeResponse(429, headers={"Retry-After": "1"}) for _ in range(5)]
    graph, _session = client(responses, [], [])
    try:
        graph.get_me()
        raise AssertionError("expected RateLimitError")
    except RateLimitError as exc:
        assert exc.retry_after == 1


def test_401_after_server_error_still_refreshes():
    tokens = []
    graph, _session = client(
        [
            FakeResponse(500, {"error": {"code": "x", "message": "down"}}),
            FakeResponse(401, {"error": {"code": "InvalidAuthenticationToken", "message": "expired"}}),
            FakeResponse(200, {"id": "me"}),
        ],
        [],
        tokens,
    )
    assert graph.get_me()["id"] == "me"
    assert tokens == [False, False, True]


def test_next_link_must_stay_on_graph():
    graph, session = client(
        [
            FakeResponse(200, {"value": [{"id": "a"}], "@odata.nextLink": "https://evil.example/steal"}),
            FakeResponse(200, {"value": [{"id": "b"}]}),
        ],
        [],
        [],
    )
    assert [item["id"] for item in graph._paged("/me/joinedTeams", limit_pages=2)] == ["a"]
    assert len(session.calls) == 1

    graph, session = client(
        [
            FakeResponse(
                200,
                {
                    "value": [{"id": "a"}],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/me/joinedTeams?$skiptoken=1",
                },
            ),
            FakeResponse(200, {"value": [{"id": "b"}]}),
        ],
        [],
        [],
    )
    assert [item["id"] for item in graph._paged("/me/joinedTeams", limit_pages=2)] == ["a", "b"]
    assert len(session.calls) == 2


def test_send_message_posts_a_channel_root():
    graph, session = client([FakeResponse(200, {"id": "root"})], [], [])
    graph.send_message("team", "channel", "<p>hi</p>")
    method, url, _headers = session.calls[0]
    assert method == "POST"
    assert url.endswith("/teams/team/channels/channel/messages")
    assert url.endswith("/replies") is False


def test_list_members_uses_channel_endpoint():
    graph, session = client([FakeResponse(200, {"value": []})], [], [])
    assert graph.list_members("team", "channel") == []
    assert session.calls[0][1].endswith("/teams/team/channels/channel/members")
