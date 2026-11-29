"""Detect Graph mentions and build structured mention payloads.

A real Teams @ requires both an <at id="N"> tag in the HTML body and a matching
entry in the mentions array. Display-name text alone is not a mention.
"""

from __future__ import annotations

import html as html_lib
import re
from typing import Any

_AT_TAG = re.compile(r"<at\b[^>]*>.*?</at>", re.IGNORECASE | re.DOTALL)
_AT_LABEL = re.compile(
    r"<at\b[^>]*\bid\s*=\s*[\"']?(\d+)[\"']?[^>]*>(.*?)</at>",
    re.IGNORECASE | re.DOTALL,
)
_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def html_to_text(value: str) -> str:
    """Drop tags and decode entities, including a second pass for double encoding."""
    if not value:
        return ""
    text = _unescape_twice(value)
    text = _AT_TAG.sub(" ", text)
    text = _TAG.sub(" ", text)
    text = _unescape_twice(text)
    return _SPACE.sub(" ", text).strip()


def _unescape_twice(value: str) -> str:
    text = value.replace("\xa0", " ").replace("\u200b", "").replace("\ufeff", "")
    for _ in range(2):
        decoded = html_lib.unescape(text)
        if decoded == text:
            break
        text = decoded
    return text


def at_tags(value: str) -> list[tuple[str, str]]:
    """Return ``(at id, visible label)`` pairs from the HTML body, in order."""
    found: list[tuple[str, str]] = []
    for match in _AT_LABEL.finditer(value or ""):
        label = _SPACE.sub(" ", _unescape_twice(match.group(2))).strip()
        found.append((match.group(1), label))
    return found


def same_user(left: str, right: str) -> bool:
    return bool(left) and bool(right) and left.casefold() == right.casefold()


def mention_users(message: dict[str, Any]) -> list[dict[str, str]]:
    """Users named by the Graph mentions array, matched to ``<at id>`` when present."""
    by_index: dict[str, dict[str, str]] = {}
    ordered: list[dict[str, str]] = []
    for item in message.get("mentions") or []:
        if not isinstance(item, dict):
            continue
        user = (item.get("mentioned") or {}).get("user") or {}
        user_id = str(user.get("id") or "")
        if not user_id:
            continue
        person = {
            "id": user_id,
            "displayName": str(user.get("displayName") or item.get("mentionText") or user_id),
            "mention_id": str(item.get("id") if item.get("id") is not None else ""),
        }
        ordered.append(person)
        if person["mention_id"]:
            by_index[person["mention_id"]] = person
    return ordered if ordered else list(by_index.values())


def mentions_user(message: dict[str, Any], user_id: str) -> bool:
    """True when the mentions array names this user id. Comparison ignores case."""
    if not user_id:
        return False
    return any(same_user(person["id"], user_id) for person in mention_users(message))


def mentions_incomplete(message: dict[str, Any]) -> bool:
    """True when the HTML has an @ tag the mentions array does not explain.

    The channel list sometimes returns the ``<at>`` body without the mentions
    array. A follow-up GET by id is what fills it in.
    """
    body = ((message.get("body") or {}).get("content")) or ""
    tags = at_tags(body)
    if not tags:
        return False
    known = {person["mention_id"] for person in mention_users(message) if person["mention_id"]}
    if not known:
        return True
    return any(index not in known for index, _label in tags)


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


def addressed_by_name(
    text: str,
    self_name: str,
    is_leader: bool,
    roster_names: list[str] | None = None,
) -> bool:
    """True when the plain text addresses this Muse by name or role title.

    Real Graph @ is still preferred. This covers messages that say
    「Muse 3」「组长」「组长名」 instead of using an @ tag.
    Only counts when the name/title appears as a vocative (start of
    message or after punctuation), and no other specific person is
    the clear target.
    """
    plain = html_to_text(text or "")
    if not plain:
        return False
    # Candidates: own display name, and "组长" when we are the leader.
    candidates: list[str] = []
    name = (self_name or "").strip()
    if name and len(name) >= 2:
        candidates.append(name)
    if is_leader:
        candidates.append("组长")
    # Also match "Muse N" style if the display name is like "Muse 3".
    if name:
        candidates.append(name.replace(" ", ""))
    if not candidates:
        return False
    # Vocative: at start, or after punctuation / newline.
    for cand in candidates:
        if not cand:
            continue
        # Escape for regex
        esc = re.escape(cand)
        # At start or after punct/space, not in the middle of a longer word
        pattern = rf"(?:^|[\s，,。；;：:！!？?]){esc}(?:[\s，,。；;：:！!？?]|$)"
        if re.search(pattern, plain):
            return True
    return False
