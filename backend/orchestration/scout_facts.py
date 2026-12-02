"""Parse structured scout facts out of a raw scout report.

Scout reports are plain text produced by the scout agent. Each line may carry a
confidence marker (``[verified]`` / ``[likely]`` / ``[unknown]``) and may end
with a source annotation such as ``（来源：topology.py:52）``.

This module is a pure utility: no I/O, no external dependencies.
"""

import re
from dataclasses import dataclass
from typing import List, Optional

# Optional leading list marker (numbered "1." / "1)" / "1-" or bullet "-" / "*")
# followed by a confidence marker. The marker is optional so that a bare
# "[verified] ..." line is recognised as well.
_CONFIDENCE_RE = re.compile(
    r"^\s*(?:(?:[\d]+[.)\-])|[*\-])?\s*\[(verified|likely|unknown)\]\s*",
    re.IGNORECASE,
)

# Trailing source annotation; both full-width (（来源：...）) and
# half-width ((来源: ...)) parentheses are supported.
_SOURCE_RE = re.compile(r"[（(]来源[：:]\s*([^）)]+)[）)]\s*$")

_LIST_PREFIX_RE = re.compile(r"^\s*(?:[\d]+[.)\-]|[*\-])\s+")


@dataclass
class ScoutFact:
    """A single structured fact extracted from a scout report."""

    content: str
    confidence: str
    source: Optional[str] = None


def parse_scout_facts(raw: str, max_items: int = 20) -> List[ScoutFact]:
    """Extract ScoutFact items from a raw scout report.

    Lines without a confidence marker default to ``"unknown"``. A trailing
    ``（来源：...）`` annotation is split off into ``ScoutFact.source`` and
    removed from ``ScoutFact.content``. At most ``max_items`` facts are
    returned; empty or whitespace-only input yields an empty list.
    """
    if not raw or not raw.strip():
        return []

    facts: List[ScoutFact] = []
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if len(facts) >= max_items:
            break

        m_conf = _CONFIDENCE_RE.match(stripped)
        if m_conf:
            confidence = m_conf.group(1).lower()
            body = stripped[m_conf.end():]
        else:
            confidence = "unknown"
            body = _LIST_PREFIX_RE.sub("", stripped)

        m_src = _SOURCE_RE.search(body)
        source = m_src.group(1).strip() if m_src else None
        content = _SOURCE_RE.sub("", body).strip()

        if content:
            facts.append(ScoutFact(content=content, confidence=confidence, source=source))

    return facts
