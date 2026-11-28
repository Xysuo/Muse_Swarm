"""Detect Graph mentions and build structured mention payloads.

A real Teams @ requires both an <at id="N"> tag in the HTML body and a matching
entry in the mentions array. Display-name text alone is not a mention.
"""

from __future__ import annotations

import html as html_lib
import re
from typing import Any

_AT_TAG = re.compile(r"<at\b[^>]*>.*?</at>", re.IGNORECASE | re.DOTALL)
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def html_to_text(value: str) -> str:
    if not value:
        return ""
    text = _AT_TAG.sub(" ", value)
    text = _TAG.sub(" ", text)
    text = html_lib.unescape(text)
    return _SPACE.sub(" ", text).strip()


def mentions_user(message: dict[str, Any], user_id: str) -> bool:
    """True only when the Graph mentions array names this user id."""
    if not user_id:
        return False
    for item in message.get("mentions") or []:
        if not isinstance(item, dict):
            continue
        user = (item.get("mentioned") or {}).get("user") or {}
        if str(user.get("id") or "") == user_id:
            return True
    return False


def mention_label(name: str | None, fallback: str) -> str:
    label = (name or "").replace("<", "").replace(">", "").strip()
    return label or fallback


def escape_html(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def build_mention_message(
    prefix: str,
    people: list[dict[str, Any]],
    suffix: str = "",
) -> tuple[str, list[dict[str, Any]]]:
    """Return HTML body and the Graph mentions array.

    mention ids start at 0. The <at> inner text matches mentionText.
    """
    parts = [escape_html(prefix)]
    mentions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for person in people:
        user_id = str(person.get("id") or "")
        if not user_id or user_id in seen:
            continue
        seen.add(user_id)
        index = len(mentions)
        label = mention_label(person.get("displayName"), user_id)
        identity = person.get("userIdentityType") or "aadUser"
        if parts[-1] and not parts[-1].endswith(" "):
            parts.append(" ")
        parts.append(f'<at id="{index}">{escape_html(label)}</at>')
        mentions.append(
            {
                "id": index,
                "mentionText": label,
                "mentioned": {
                    "user": {
                        "id": user_id,
                        "displayName": label,
                        "userIdentityType": identity,
                    }
                },
            }
        )
    if suffix:
        parts.append(" " + escape_html(suffix))
    body = "".join(parts).strip()
    html = f"<p>{body}</p>"
    return html, mentions


def sender_of(message: dict[str, Any]) -> dict[str, str] | None:
    user = ((message.get("from") or {}).get("user") or {})
    user_id = str(user.get("id") or "")
    if not user_id:
        return None
    return {
        "id": user_id,
        "displayName": mention_label(user.get("displayName"), user_id),
        "userIdentityType": str(user.get("userIdentityType") or ""),
    }


def normalize_member(raw: dict[str, Any]) -> dict[str, str] | None:
    user_id = str(raw.get("userId") or (raw.get("user") or {}).get("id") or "")
    if not user_id:
        return None
    name = raw.get("displayName") or (raw.get("user") or {}).get("displayName") or user_id
    identity = (
        raw.get("userIdentityType")
        or (raw.get("user") or {}).get("userIdentityType")
        or "aadUser"
    )
    return {
        "id": user_id,
        "displayName": mention_label(str(name), user_id),
        "userIdentityType": str(identity),
    }
