"""Keyword intent parser for channel role claims.

A future LLM classifier can be passed in. It is consulted only when keywords
do not recognize the message, and it cannot override a keyword hit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Protocol

from muse_swarm.mentions import html_to_text

ASSIGN_LEADER = "assign_leader"
ASSIGN_MEMBER = "assign_member"
ANNOUNCE_MEMBER = "announce_member"
NONE = "none"

# Formal assignment phrases, plus a few explicit spoken forms.
# Avoid matching recipient uses like 「汇报给组长」「交给组长」「组长是…」.
_GAP = r"(?:本频道的|本频道|的)?"
_ASSIGN = re.compile(
    r"(?:"
    # Formal
    r"(?:请)?你是"
    r"|(?:请)?(?:你)?(?:担任|任命为|作为)"
    r"|任命(?:[^，。；;\n]{0,24}?)?为"
    # Explicit spoken: 叫你组长 / 叫组长 / 你当组长 / 当组长 / 做组长 / 当上组长
    # but not 做好…组长, 做完…组长, 汇报给组长, 交给组长
    r"|(?:请)?叫你?"
    r"|(?:请)?你(?:当|做|当上)"
    r"|(?<![好完了给交])(?:当|当上)(?!好)"
    r"|(?<![好完了给交])做(?!好|完|成)"
    r")" + _GAP + r"(组长|组员)"
)
# Only a very short message that is essentially just the role word (optionally after an @).
_LOOSE_ROLE = re.compile(r"^(?:\s|\uE000[^\uE001]*\uE001)*?(组长|组员)\s*$")
_ANNOUNCE_MEMBER = re.compile(r"我(?:已|已经|来|要|将)?(?:认领|担任|接受|是|成为).{0,12}组员")
_EN_LEADER = re.compile(
    r"\b(?:(?:please|kindly)\s+)?(?:act|serve)\s+as(?:\s+the|\s+a)?\s+leader\b"
    r"|\bbe\s+the\s+leader\b"
    r"|\byou\s+are\s+the\s+leader\b"
    r"|\bclaim\s+the\s+leader\s+role\b",
    re.IGNORECASE,
)
_EN_MEMBER = re.compile(
    r"\b(?:(?:please|kindly)\s+)?(?:act|serve)\s+as(?:\s+the|\s+a)?\s+member\b"
    r"|\bbe\s+a\s+member\b"
    r"|\bjoin\s+as\s+a?\s*member\b"
    r"|\byou\s+are\s+(?:a|the)\s+member\b"
    r"|\bclaim\s+the\s+member\s+role\b",
    re.IGNORECASE,
)
_EN_ANN_MEMBER = re.compile(
    r"\bi\s+(?:am|claim|accept|become)(?:\s+the|\s+a)?\s+member\b",
    re.IGNORECASE,
)
_AT_TAG = re.compile(
    r"<at\b[^>]*\bid\s*=\s*[\"']?(\d+)[\"']?[^>]*>.*?</at>",
    re.IGNORECASE | re.DOTALL,
)
_PLAIN_AT = re.compile(r"@([^\s@，,。；;：:]+)")
_MARKER = re.compile("\uE000([^\uE001]*)\uE001")


@dataclass(frozen=True)
class Intent:
    kind: str

    @property
    def actionable(self) -> bool:
        return self.kind != NONE


class IntentClassifier(Protocol):
    """Reserved for a later LLM. Return Intent(kind='none') when unsure."""

    def classify(self, text: str) -> Intent: ...


def parse_intent(text: str) -> Intent:
    return intent_for_user(text, "")


def intent_for_user(text: str, user_id: str, mentions: list | None = None) -> Intent:
    """Role for one mentioned user. A mixed message can assign different roles."""
    groups = role_bindings(text, mentions)
    bound: dict[str, str] = {}
    for role, users in groups:
        for uid in users:
            bound[uid] = role
    if user_id and user_id in bound:
        return Intent(bound[user_id])
    roles = {role for role, _users in groups}
    if len(roles) == 1 and not bound:
        return Intent(next(iter(roles)))
    if groups:
        return Intent(NONE)
    return _fallback_intent(text)


def role_bindings(text: str, mentions: list | None = None) -> list[tuple[str, tuple[str, ...]]]:
    """Assignment phrases in order, each with the @ targets that sit nearest to it."""
    marked = _insert_markers(text or "", mentions)
    hits = _hits(marked)
    if not hits:
        return []
    positions = [(match.start(), match.group(1)) for match in _MARKER.finditer(marked)]
    groups: list[tuple[str, tuple[str, ...]]] = []
    prev = 0
    for start, end, role in hits:
        users = [uid for pos, uid in positions if uid and prev <= pos < end]
        groups.append((role, tuple(users)))
        prev = end
    last_end = hits[-1][1]
    trailing = [uid for pos, uid in positions if uid and pos >= last_end]
    if trailing:
        role, users = groups[-1]
        groups[-1] = (role, users + tuple(trailing))
    return groups


def _hits(marked: str) -> list[tuple[int, int, str]]:
    found = []
    for match in _ASSIGN.finditer(marked):
        if _negated(marked, match.start()) or _first_person(marked, match.start()):
            continue
        role = ASSIGN_LEADER if match.group(1) == "组长" else ASSIGN_MEMBER
        found.append((match.start(), match.end(), role))
    # Fallback: short plain "组长"/"组员" near a mention marker.
    if not found:
        for match in _LOOSE_ROLE.finditer(marked):
            if _negated(marked, match.start()) or _first_person(marked, match.start()):
                continue
            role = ASSIGN_LEADER if match.group(1) == "组长" else ASSIGN_MEMBER
            found.append((match.start(), match.end(), role))
    return found


def _insert_markers(text: str, mentions: list | None) -> str:
    by_index: dict[int, str] = {}
    for item in mentions or []:
        if not isinstance(item, dict) or item.get("id") is None:
            continue
        user = (item.get("mentioned") or {}).get("user") or {}
        user_id = str(user.get("id") or "")
        if not user_id:
            continue
        try:
            by_index[int(item["id"])] = user_id
        except (TypeError, ValueError):
            continue

    def repl_tag(match: re.Match[str]) -> str:
        user_id = by_index.get(int(match.group(1)), "")
        if not user_id:
            return " "
        return f"\uE000{user_id}\uE001"

    marked = _AT_TAG.sub(repl_tag, text)
    if mentions:
        return marked

    def repl_plain(match: re.Match[str]) -> str:
        return f"\uE000{match.group(1)}\uE001"

    return _PLAIN_AT.sub(repl_plain, marked)


def _fallback_intent(text: str) -> Intent:
    plain = html_to_text(text or "")
    leader = bool(_EN_LEADER.search(plain))
    member = bool(_EN_MEMBER.search(plain))
    if leader and not member:
        return Intent(ASSIGN_LEADER)
    if member and not leader:
        return Intent(ASSIGN_MEMBER)
    if _ANNOUNCE_MEMBER.search(plain) or _EN_ANN_MEMBER.search(plain):
        return Intent(ANNOUNCE_MEMBER)
    return Intent(NONE)


def _negated(text: str, start: int) -> bool:
    prefix = text[max(0, start - 2) : start]
    return prefix.endswith("不") or prefix.endswith("不要") or prefix.endswith("不用")


def _first_person(text: str, start: int) -> bool:
    window = text[max(0, start - 8) : start]
    return bool(re.search(r"我(?:已|已经|来|要|将)?(?:认领|担任|接受|是|成为)?$", window))


class KeywordCommandParser:
    def __init__(self, classifier: IntentClassifier | None = None) -> None:
        self.classifier = classifier

    def parse(self, text: str) -> Intent:
        return self.intent_for(text, "")

    def intent_for(self, text: str, user_id: str, mentions: list | None = None) -> Intent:
        intent = intent_for_user(text, user_id, mentions)
        if intent.kind != NONE or self.classifier is None:
            return intent
        try:
            extra = self.classifier.classify(html_to_text(text or ""))
        except Exception:
            return intent
        if extra is None or extra.kind == NONE:
            return intent
        return extra
