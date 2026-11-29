"""Routing footers attached to Muse-authored task messages.

The footer is machine-readable routing (task id, subtask, role, leader). It is
not task prose. The Muse supplies the words; the daemon only appends this.
"""

from __future__ import annotations

import re

from muse_swarm.mentions import html_to_text

_FOOTER = re.compile(r"\[\[\s*muse\b(.*?)\]\]", re.IGNORECASE | re.DOTALL)


def protocol_footer(**fields: str) -> str:
    parts = [f"{key}={value}" for key, value in fields.items() if value]
    return "[[muse " + " ".join(parts) + "]]"


def parse_footer(text: str) -> dict[str, str]:
    plain = html_to_text(text or "")
    match = _FOOTER.search(plain)
    if not match:
        return {}
    body = re.sub(r"\s*=\s*", "=", match.group(1))
    found: dict[str, str] = {}
    for part in body.split():
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        if key and value:
            found[key] = value
    return found


def strip_footer(text: str) -> str:
    plain = html_to_text(text or "")
    return _FOOTER.sub(" ", plain).strip()
