"""Which numbers in an agent's answer were never looked up (ADR-0067).

Small models sometimes state a number they made up. The check is deliberately simple and explainable: a number in the
answer counts as looked up when it appears, possibly rounded or written as a percentage or in thousands or millions,
in a tool result of this turn or in the conversation. It cannot tell a calculated number from an invented one, so the
result is a note to the reader and never blocks an answer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# A number on its own: not part of a name (fct_2024, run-42), a date, a version or a time.
_NUMBER = re.compile(
    r"(?<![\w.:/-])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w:/-]|\.\d)(\s*(?:%|percent|thousand|million|billion))?",
    re.I,
)
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s", re.M)
_SCALE = {"%": 0.01, "percent": 0.01, "thousand": 1e3, "million": 1e6, "billion": 1e9}
SMALL_COUNT = 12  # "3 tables": counting what a tool listed is not a made-up number
MAX_REPORTED = 5


def _known(sources: Iterable[str]) -> set[float]:
    return {float(m) for text in sources for m in re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text))}


def not_looked_up(answer: str, sources: list[str], used_tools: bool) -> list[str]:
    """The numbers in ``answer``, as written, that appear in none of ``sources`` (tool results and the conversation)."""
    text = _LIST_MARKER.sub(" ", _CODE.sub(" ", answer))
    known = _known(sources)
    out: list[str] = []
    for m in _NUMBER.finditer(text):
        raw, unit = m.group(1).replace(",", ""), (m.group(2) or "").strip().lower()
        value, decimals = float(raw), len(raw.partition(".")[2])
        if used_tools and not unit and decimals == 0 and value <= SMALL_COUNT:
            continue
        scale = _SCALE.get(unit, 1.0)
        half = 0.5 * 10**-decimals + 1e-9  # what rounding to the shown decimals can change
        # A percentage may be stored as 0.25 or as 25.
        if any(abs(k / s - value) <= half for k in known for s in {1.0, scale}):
            continue
        shown = m.group(0).strip()
        if shown not in out:
            out.append(shown)
    return out[:MAX_REPORTED]
