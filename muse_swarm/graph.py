"""Microsoft Graph client with 429 Retry-After and 5xx exponential backoff."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable
from urllib.parse import urlparse

import requests

from muse_swarm.logging_setup import get_logger, redact
from muse_swarm.mentions import normalize_member

logger = get_logger()

TokenProvider = Callable[..., str]
Sleeper = Callable[[float], None]


class GraphError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        self.status = status
        self.code = code
        super().__init__(f"Graph {status} {code}: {redact(message)[:300]}")


class RateLimitError(GraphError):
    def __init__(self, retry_after: float, code: str = "tooManyRequests", message: str = "") -> None:
        self.retry_after = retry_after
        super().__init__(429, code, message or f"retry after {retry_after}")


class ServerError(GraphError):
    pass


class GraphAuthError(GraphError):
    pass


class ClientError(GraphError):
    pass


class TransientError(GraphError):
    def __init__(self, message: str) -> None:
        super().__init__(0, "network", message)


def parse_retry_after(value: str | None, default: float, *, now: datetime | None = None) -> float:
    if not value:
        return default
    text = value.strip()
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        return max(0.0, seconds)
    try:
        when = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError):
        return default
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    current = now or datetime.now(timezone.utc)
    return max(0.0, (when - current).total_seconds())


class GraphClient:
    def __init__(
        self,
        base_url: str,
        token_provider: TokenProvider,
        *,
        session: requests.Session | None = None,
        sleeper: Sleeper = time.sleep,
        max_attempts: int = 5,
        timeout: tuple[float, float] = (5, 30),
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.token_provider = token_provider
        self.session = session or requests.Session()
        self.sleeper = sleeper
        self.max_attempts = max_attempts
        self.timeout = timeout

    def get_me(self) -> dict[str, Any]:
        return self._request("GET", "/me")

    def list_joined_teams(self) -> list[dict[str, Any]]:
        return self._paged("/me/joinedTeams")

    def list_channels(self, team_id: str) -> list[dict[str, Any]]:
        return self._paged(f"/teams/{team_id}/channels")

    def list_messages(self, team_id: str, channel_id: str, top: int = 20) -> list[dict[str, Any]]:
        page = max(1, min(int(top), 50))
        return self._paged(
            f"/teams/{team_id}/channels/{channel_id}/messages",
            params={"$top": str(page)},
            limit_pages=1,
        )

    def list_replies(self, team_id: str, channel_id: str, root_id: str) -> list[dict[str, Any]]:
        return self._paged(
            f"/teams/{team_id}/channels/{channel_id}/messages/{root_id}/replies",
            params={"$top": "50"},
            limit_pages=1,
        )

    def get_channel_message(self, team_id: str, channel_id: str, message_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/teams/{team_id}/channels/{channel_id}/messages/{message_id}",
        )

    def get_reply(self, team_id: str, channel_id: str, root_id: str, reply_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            f"/teams/{team_id}/channels/{channel_id}/messages/{root_id}/replies/{reply_id}",
        )


    def get_files_folder(self, team_id: str, channel_id: str) -> dict[str, Any]:
        """Return the channel's SharePoint files folder driveItem."""
        return self._request(
            "GET",
            f"/teams/{team_id}/channels/{channel_id}/filesFolder",
        )

    def upload_channel_file(
        self,
        team_id: str,
        channel_id: str,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
    ) -> dict[str, Any]:
        """Upload a file into the channel files folder.

        Small files (<= 4 MiB) use a single PUT. Larger files use an upload
        session. Returns the driveItem.
        """
        folder = self.get_files_folder(team_id, channel_id)
        drive_id = str((folder.get("parentReference") or {}).get("driveId") or "")
        folder_id = str(folder.get("id") or "")
        if not drive_id or not folder_id:
            raise GraphError(0, "noDrive", "filesFolder missing driveId or id")
        safe_name = filename.replace("/", "_").replace("\\", "_")
        if len(content) <= 4 * 1024 * 1024:
            return self._request(
                "PUT",
                f"/drives/{drive_id}/items/{folder_id}:/{safe_name}:/content",
                data=content,
                content_type=content_type,
            )
        # Large file: create upload session and PUT ranges.
        session = self._request(
            "POST",
            f"/drives/{drive_id}/items/{folder_id}:/{safe_name}:/createUploadSession",
            json_body={"item": {"@microsoft.graph.conflictBehavior": "replace"}},
        )
        upload_url = str(session.get("uploadUrl") or "")
        if not upload_url:
            raise GraphError(0, "noSession", "createUploadSession returned no uploadUrl")
        chunk = 5 * 1024 * 1024
        total = len(content)
        start = 0
        result: dict[str, Any] = {}
        while start < total:
            end = min(start + chunk, total) - 1
            piece = content[start : end + 1]
            headers = {
                "Content-Length": str(len(piece)),
                "Content-Range": f"bytes {start}-{end}/{total}",
            }
            resp = self.session.put(upload_url, headers=headers, data=piece, timeout=self.timeout)
            if resp.status_code not in (200, 201, 202):
                raise GraphError(resp.status_code, "upload", resp.text[:200])
            if resp.status_code in (200, 201):
                result = resp.json()
            start = end + 1
        return result

    def list_members(self, team_id: str, channel_id: str) -> list[dict[str, str]]:
        people: list[dict[str, str]] = []
        seen: set[str] = set()
        for raw in self._paged(f"/teams/{team_id}/channels/{channel_id}/members", limit_pages=1):
            member = normalize_member(raw)
            if not member or member["id"] in seen:
                continue
            seen.add(member["id"])
            people.append(member)
        return people

    def send_reply(
        self,
        team_id: str,
        channel_id: str,
        root_id: str,
        html: str,
        mentions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {
            "body": {"contentType": "html", "content": html},
        }
        if mentions:
            body["mentions"] = mentions
        return self._request(
            "POST",
            f"/teams/{team_id}/channels/{channel_id}/messages/{root_id}/replies",
            json_body=body,
        )

    def send_message(
        self,
        team_id: str,
        channel_id: str,
        html: str,
        mentions: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Post a new channel root message.

        Same ChannelMessage.Send permission as send_reply. Use this when the
        task thread is closed or already at the reply-round cap, or when the
        Muse is starting a topic that must be tracked on its own. The body
        should cite the source thread id.
        """
        body: dict[str, Any] = {
            "body": {"contentType": "html", "content": html},
        }
        if mentions:
            body["mentions"] = mentions
        return self._request(
            "POST",
            f"/teams/{team_id}/channels/{channel_id}/messages",
            json_body=body,
        )

    def _paged(self, url: str, params: dict[str, str] | None = None, limit_pages: int = 1) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        next_url: str | None = url
        next_params = params
        pages = 0
        while next_url and pages < limit_pages:
            payload = self._request("GET", next_url, params=next_params)
            items.extend(payload.get("value") or [])
            next_url = _graph_next_link(payload.get("@odata.nextLink"))
            next_params = None
            pages += 1
        return items

    def _request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
        data: bytes | None = None,
        content_type: str | None = None,
    ) -> dict[str, Any]:
        full = url if url.startswith("https://") else f"{self.base_url}/{url.lstrip('/')}"
        force_refresh = False
        did_refresh = False
        network_tries = 0
        for attempt in range(self.max_attempts):
            token = self.token_provider(force_refresh=force_refresh)
            force_refresh = False
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": "MuseSwarm/0.1",
            }
            try:
                if data is not None and content_type:
                    headers["Content-Type"] = content_type
                response = self.session.request(
                    method,
                    full,
                    headers=headers,
                    params=params,
                    json=json_body,
                    data=data,
                    timeout=self.timeout,
                )
            except (requests.Timeout, requests.ConnectionError) as exc:
                network_tries += 1
                if network_tries >= self.max_attempts:
                    raise TransientError(redact(str(exc))) from exc
                self.sleeper(min(2 ** network_tries, 60))
                continue

            if response.status_code == 401 and not did_refresh:
                did_refresh = True
                force_refresh = True
                continue
            if response.status_code == 429:
                wait = min(parse_retry_after(response.headers.get("Retry-After"), default=min(2 ** attempt, 60)), 900)
                if attempt >= self.max_attempts - 1:
                    code, message = _error_parts(response)
                    raise RateLimitError(wait, code or "tooManyRequests", message)
                logger.info("Graph 429，按 Retry-After 等待 %.0f 秒", wait)
                self.sleeper(wait)
                continue
            if response.status_code >= 500:
                if attempt >= self.max_attempts - 1:
                    code, message = _error_parts(response)
                    raise ServerError(response.status_code, code, message)
                delay = min(2 ** attempt, 60)
                logger.info("Graph %s，%.0f 秒后重试", response.status_code, delay)
                self.sleeper(delay)
                continue
            if response.status_code == 401:
                code, message = _error_parts(response)
                raise GraphAuthError(401, code, message)
            if response.status_code >= 400:
                code, message = _error_parts(response)
                raise ClientError(response.status_code, code, message)
            if response.status_code == 204 or not response.content:
                return {}
            try:
                payload = response.json()
            except ValueError as exc:
                raise TransientError("Graph 返回了无法解析的响应") from exc
            if not isinstance(payload, dict):
                return {"value": payload}
            return payload
        raise TransientError("Graph 请求在重试后仍失败")


def _graph_next_link(url: object) -> str | None:
    if not isinstance(url, str) or not url:
        return None
    host = (urlparse(url).hostname or "").lower()
    if host != "graph.microsoft.com":
        logger.warning("忽略非 Graph 主机的 nextLink：%s", host or url)
        return None
    return url


def _error_parts(response: requests.Response) -> tuple[str, str]:
    try:
        body = response.json()
    except ValueError:
        body = {}
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict):
        return str(error.get("code") or ""), redact(str(error.get("message") or ""))
    text = redact(response.text or "")
    return "", text[:200]
