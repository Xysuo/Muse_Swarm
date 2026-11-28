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
ANNOUNCE_LEADER = "announce_leader"
ANNOUNCE_MEMBER = "announce_member"
NONE = "none"

_DIRECTED_VERBS = ("担任", "作为", "任命为", "成为", "当", "做")
_ANNOUNCE = re.compile(
    r"我(?:已|已经|来|要|将)?(?:认领|担任|接受|是|成为).{0,12}(组长|组员)"
)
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
_EN_ANN_LEADER = re.compile(
    r"\bi\s+(?:am|claim|accept|become)(?:\s+the|\s+a)?\s+leader\b",
    re.IGNORECASE,
)
_EN_ANN_MEMBER = re.compile(
    r"\bi\s+(?:am|claim|accept|become)(?:\s+the|\s+a)?\s+member\b",
    re.IGNORECASE,
)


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
    plain = html_to_text(text or "")
    directed_leader = _directed(plain, "组长") or bool(_EN_LEADER.search(plain))
    directed_member = _directed(plain, "组员") or bool(_EN_MEMBER.search(plain))
    announce_leader = bool(_announce(plain, "组长") or _EN_ANN_LEADER.search(plain))
    announce_member = bool(_announce(plain, "组员") or _EN_ANN_MEMBER.search(plain))

    if directed_leader and directed_member:
        return Intent(NONE)
    if directed_member:
        return Intent(ASSIGN_MEMBER)
    if directed_leader:
        return Intent(ASSIGN_LEADER)
    if announce_leader and announce_member:
        return Intent(NONE)
    if announce_member:
        return Intent(ANNOUNCE_MEMBER)
    if announce_leader:
        return Intent(ANNOUNCE_LEADER)
    return Intent(NONE)


def _announce(text: str, role: str) -> bool:
    for match in _ANNOUNCE.finditer(text):
        if match.group(1) == role:
            return True
    return False


def _directed(text: str, role: str) -> bool:
    verbs = "|".join(re.escape(verb) for verb in _DIRECTED_VERBS)
    pattern = re.compile(rf"(?:{verbs}).{{0,8}}{role}")
    for match in pattern.finditer(text):
        if _negated(text, match.start()):
            continue
        if _first_person(text, match.start()):
            continue
        return True
    return False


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
        intent = parse_intent(text)
        if intent.kind != NONE or self.classifier is None:
            return intent
        try:
            extra = self.classifier.classify(html_to_text(text or ""))
        except Exception:
            return intent
        if extra is None or extra.kind == NONE:
            return intent
        return extra
