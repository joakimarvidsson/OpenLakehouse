"""Which numbers in an agent's answer were never looked up (ADR-0067).

Small models sometimes state a number they made up. The check is deliberately simple and explainable: a number in the
answer counts as looked up when it appears, possibly rounded or written as a percentage or in thousands or millions,
in a tool result of this turn or in the conversation.

A number that was worked out from two others in the same answer is worked out again here (ADR-0169): language models do
sums by feel, and are often a digit off. Any other number may be right or invented, so the result is a note to the
reader and never blocks an answer.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from itertools import permutations
from typing import NamedTuple

# A number on its own: not part of a name (fct_2024, run-42), a date, a version or a time.
_NUMBER = re.compile(
    r"(?<![\w.:/-])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w:/-]|\.\d)(\s*(?:%|percent|thousand|million|billion))?",
    re.I,
)
_CODE = re.compile(r"```.*?```|`[^`\n]*`", re.S)
# A minus after a digit or a letter is a dash, as in 2019-2020
_SIGNED = re.compile(r"(?<![\w.-])-?\d+(?:\.\d+)?|(?<=\w-)\d+(?:\.\d+)?")
_LIST_MARKER = re.compile(r"^\s*\d+[.)]\s", re.M)
_SCALE = {"%": 0.01, "percent": 0.01, "thousand": 1e3, "million": 1e6, "billion": 1e9}
SMALL_COUNT = 12  # "3 tables": counting what a tool listed is not a made-up number
MAX_REPORTED = 5
MAX_PARTS = 12  # numbers of an answer that others may be worked out from; more would fit anything by chance
MIN_DIGITS = 3  # likewise: "40%" is close to some share of any two numbers
NEARLY = 0.005  # so close to a result that it is meant to be it


class Wrong(NamedTuple):
    shown: str  # as written in the answer
    sum: str  # such as "1,244 - 1,211 = 33"


class Checked(NamedTuple):
    unknown: list[str]  # neither looked up nor worked out from what the answer says
    wrong: list[Wrong]  # worked out, but not right


class _Part(NamedTuple):
    shown: str
    value: float  # as exact as the tool gave it, without "million"
    percent: bool


def _known(sources: Iterable[str]) -> set[float]:
    return {float(m) for text in sources for m in re.findall(r"\d+(?:\.\d+)?", re.sub(r"(?<=\d),(?=\d{3})", "", text))}


def _below_zero(shown: float, step: float, sources: list[str]) -> float | None:
    """The value that an answer writes with a plus, when the sources have it below zero only (ADR-0256)."""
    signs: dict[bool, list[float]] = {True: [], False: []}
    for text in sources:
        for m in _SIGNED.findall(re.sub(r"(?<=\d),(?=\d{3})", "", text)):
            if abs(abs(float(m)) - shown) <= step * 1.001:
                signs[float(m) < 0].append(float(m))
    return min(signs[True], key=lambda v: abs(-v - shown)) if signs[True] and not signs[False] else None


def _results(parts: list[_Part], percent: bool) -> Iterator[tuple[float, str]]:
    """What people work out from two numbers, and how."""
    for a, b in permutations(parts, 2):
        if a.percent == b.percent == percent and a.value > b.value:
            yield a.value - b.value, f"{a.shown} - {b.shown}"
            yield a.value + b.value, f"{a.shown} + {b.shown}"
        if percent and not (a.percent or b.percent) and b.value:
            yield abs(100 * (a.value / b.value - 1)), f"the change from {b.shown} to {a.shown} in %"
            yield 100 * a.value / b.value, f"{a.shown} as % of {b.shown}"
        elif not (percent or a.percent or b.percent) and a.value > b.value > 0:
            yield a.value / b.value, f"{a.shown} / {b.shown}"


def check(answer: str, sources: list[str], used_tools: bool) -> Checked:
    """The numbers in ``answer``, as written, that appear in none of ``sources`` (tool results and the conversation)
    and are not right results of two that do."""
    text = _LIST_MARKER.sub(" ", _CODE.sub(" ", answer))
    known = _known(sources)
    parts: list[_Part] = []
    open_: dict[str, tuple[float, float, bool, int]] = {}
    turned: list[Wrong] = []
    for m in _NUMBER.finditer(text):
        raw, unit = m.group(1).replace(",", ""), (m.group(2) or "").strip().lower()
        value, decimals = float(raw), len(raw.partition(".")[2])
        if used_tools and not unit and decimals == 0 and value <= SMALL_COUNT:
            continue
        percent, scale = unit in ("%", "percent"), _SCALE.get(unit, 1.0)
        times = 1.0 if percent else scale
        half = 0.5 * 10**-decimals + 1e-9  # what rounding to the shown decimals can change
        shown = m.group(0).strip()
        if (
            text[: m.start()].endswith("+")
            and value
            and (is_ := _below_zero(value, 10**-decimals, sources)) is not None
        ):
            if all(w.shown != f"+{shown}" for w in turned):
                turned.append(Wrong(f"+{shown}", f"+{shown} is {is_:,.10g} in the result, so it fell"))
            continue
        # A percentage may be stored as 0.25 or as 25.
        near = [k / s for k in known for s in {1.0, scale} if abs(k / s - value) <= half]
        if not near:
            open_.setdefault(
                shown, (value * times, 10**-decimals * times, percent, len(raw.replace(".", "").strip("0")))
            )
        elif unit or decimals or not 1900 <= value <= 2100:  # a year is no amount
            part = _Part(shown, min(near, key=lambda k: abs(k - value)) * times, percent)
            if part not in parts:
                parts.append(part)
    unknown, wrong = [], []
    for shown, (value, step, percent, digits) in open_.items():
        if digits >= MIN_DIGITS and len(parts) <= MAX_PARTS:
            off, right, how = min(((abs(r - value), r, how) for r, how in _results(parts, percent)), default=(0, 0, ""))
            if how and off <= step * 1.001:  # cut off instead of rounded is fine
                continue
            if how and off <= NEARLY * value:
                decimals = 2 if percent or step < 1 else 0
                wrong.append(Wrong(shown, f"{how} = {right:,.{decimals}f}"))
                continue
        unknown.append(shown)
    return Checked(unknown[:MAX_REPORTED], [*turned, *wrong][:MAX_REPORTED])


def not_looked_up(answer: str, sources: list[str], used_tools: bool) -> list[str]:
    return check(answer, sources, used_tools).unknown
