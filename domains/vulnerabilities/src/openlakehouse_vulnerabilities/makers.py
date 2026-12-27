"""One name for each maker. The same company writes itself "Google", "Google Inc." and "Google LLC", and the NVD
calls it "google"."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable

# Written where nobody is named
NOBODY = {"", "na", "unknown", "unspecified", "none", "undefined", "multiple", "multiplevendors", "vendor", "various"}
LEGAL = re.compile(
    r"\b(incorporated|inc|corporation|corp|limited|ltd|llc|gmbh|ag|co|company|plc|bv|sa|srl|kg|"
    r"software foundation|foundation|project)\b\.?"
)
END = re.compile(rf",?\s+({LEGAL.pattern})$", re.IGNORECASE)
ENOUGH, SHARE = 3, 0.6


def key(name: str | None) -> str | None:
    """The name without its legal form and signs, or nothing where nobody is named."""
    text = re.sub(r"\(.*?\)", " ", (name or "").lower().replace("\\", ""))
    short = re.sub(r"[\W_]+", "", LEGAL.sub(" ", text.replace("_", " ")))
    found = short or re.sub(r"[\W_]+", "", text)
    return None if found in NOBODY else found


def same(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """What the NVD calls a maker, learned from the flaws where both name exactly one: (own name, name at the NVD)."""
    seen: dict[str, Counter[str]] = defaultdict(Counter)
    for own, theirs in pairs:
        seen[own][theirs] += 1
    learned = {}
    for own, names in seen.items():
        theirs, n = names.most_common(1)[0]
        if n >= ENOUGH and n >= SHARE * names.total():
            learned[own] = theirs
    return learned


def label(maker: str, names: Counter[str], fallback: str) -> str:
    """The name that is written most often, without the legal form. "Spring" belongs to VMware, but does not name it."""
    short: Counter[str] = Counter()
    for name, n in names.items():
        if key(name) == maker:
            text = re.sub(r"\(.*?\)", "", name).strip()
            while (cut := END.sub("", text)) != text and cut:
                text = cut
            short[text] += n
    # "intel" and "Intel" are the same: the one with a capital letter reads better.
    best = max(short, key=lambda t: (t != t.lower(), short[t]), default="")
    if best and best != best.lower():
        return best
    text = (best or fallback).replace("\\", "").replace("_", " ")
    return text.title()
