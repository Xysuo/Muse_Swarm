"""Per-channel role claims parsed from Teams text.

Each Muse claims one concrete role in each channel. The roster is learned from
those messages, because VMs do not share a filesystem.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from muse_swarm.mentions import html_to_text

# Canonical role names. Chinese aliases map onto these; anything else is kept
# as a custom role token.
_ALIASES = {
    "组长": "leader",
    "leader": "leader",
    "组员": "member",
    "member": "member",
    "研究员": "researcher",
    "researcher": "researcher",
    "开发": "developer",
    "开发者": "developer",
    "developer": "developer",
    "测试": "tester",
    "测试员": "tester",
    "tester": "tester",
    "审核": "reviewer",
    "审核员": "reviewer",
    "reviewer": "reviewer",
    "监督": "supervisor",
    "监督员": "supervisor",
    "supervisor": "supervisor",
}

REVIEW_ROLES = frozenset({"reviewer", "supervisor"})

_SPECIALTY = re.compile(r"(?:专长|擅长)\s*[:：]?\s*(.+)$")
# Stop at whitespace and common punctuation / ellipsis so 「本频道了……」
# does not swallow the trailing dots into the token.
_ROLE_TOKEN = r"([^\s。，,；;：:！!？?…·]+)"
_SELF_CHANNEL = re.compile(r"我已认领本频道\s*" + _ROLE_TOKEN)
_SELF_SHORT = re.compile(r"我认领\s*" + _ROLE_TOKEN)
# A bare 「认领 <role>」 while this Muse is @-mentioned is an instruction for
# us, not a first-person announcement. 「已认领」 is excluded so the invite
# text 「我已认领本频道组长」 is not treated as an order.
_ORDER = re.compile(r"(?<!已)认领\s*" + _ROLE_TOKEN)


@dataclass(frozen=True)
class RoleClaim:
    role: str
    specialty: str
    kind: str  # "self" (speaker already holds it) or "order" (speaker assigns us)


# Particles and fillers that must not become a role.
# 「我已认领本频道了」 and 「认领一下组员」 used to capture these.
_PARTICLES = frozenset({
    "了", "一下", "的", "啊", "吧", "呢", "哦", "呀", "吗", "啦", "嘛",
    "着", "过", "来", "去", "上", "下", "里", "中",
})

def normalize_role(token: str) -> str:
    cleaned = (token or "").strip()
    if cleaned.endswith("身份") and len(cleaned) > 2:
        cleaned = cleaned[: -len("身份")]
    # 「认领本频道组长」 should be 「组长」.
    for prefix in ("本频道的", "本频道"):
        if cleaned.startswith(prefix) and len(cleaned) > len(prefix):
            cleaned = cleaned[len(prefix):]
            break
    # Strip a leading particle so 「一下组员」 becomes 「组员」.
    for particle in ("一下", "一个", "个"):
        if cleaned.startswith(particle) and len(cleaned) > len(particle):
            cleaned = cleaned[len(particle):]
            break
    if cleaned in _PARTICLES or not cleaned:
        return ""
    if cleaned in _ALIASES:
        return _ALIASES[cleaned]
    lowered = cleaned.lower()
    if lowered in _ALIASES:
        return _ALIASES[lowered]
    return cleaned


def is_review_role(role: str | None) -> bool:
    return bool(role) and role in REVIEW_ROLES


def parse_specialty_report(text: str) -> tuple[str, str] | None:
    """A member's own specialty or wished role. It does not grant an official role.

    Example: 「自报专长：实现接口，意向 developer」.
    """
    plain = html_to_text(text)
    if "自报专长" not in plain:
        return None
    specialty = ""
    intent = ""
    spec = re.search(r"自报专长\s*[:：]\s*([^，,]+)", plain)
    if spec:
        specialty = spec.group(1).strip()
    wished = re.search(r"意向\s*[:：]?\s*([^\s。，,]+)", plain)
    if wished:
        intent = normalize_role(wished.group(1))
    if not specialty and not intent:
        return None
    return specialty, intent


def parse_role_claim(text: str) -> RoleClaim | None:
    """Return a role claim, or None when the text is not a claim.

    「我已认领本频道组员身份」 stays a member announcement. 「@Muse 认领 developer」
    is an order for the mentioned Muse. A specialty may follow 专长 or 擅长.
    """
    plain = html_to_text(text)
    if not plain or "认领" not in plain:
        return None
    specialty = ""
    spec = _SPECIALTY.search(plain)
    if spec:
        specialty = spec.group(1).strip()
        plain = plain[: spec.start()].rstrip(" ，,。:：")
    match = _SELF_CHANNEL.search(plain)
    kind = "self"
    if match is None:
        match = _SELF_SHORT.search(plain)
    if match is None:
        match = _ORDER.search(plain)
        kind = "order"
    if match is None:
        return None
    role = normalize_role(match.group(1))
    if not role:
        return None
    return RoleClaim(role, specialty, kind)
