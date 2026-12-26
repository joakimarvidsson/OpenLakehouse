"""Download monthly figures of European countries from Eurostat's dissemination interface.

It needs no key. The data may be used for anything when the source is named and changes are stated.
"""

from __future__ import annotations

import itertools
import json
import re

import httpx
from openlakehouse.pipelines.download import SourceError, client, get_text

from .indicators import ALWAYS, INDICATORS
from .places import PLACES

WHAT = "Eurostat's interface"
VALUE_COLUMNS = ("indicator", "eurostat_code", "month", "value", "flag")
Row = dict[str, str | None]


def question(table: str) -> dict[str, str | list[str]]:
    """Everything that our figures need of a table, in one question."""
    lines = [i.line for i in INDICATORS if i.table == table]
    wanted = {k: list(dict.fromkeys(line[k] for line in lines)) for k in lines[0]}
    return {"format": "JSON", "lang": "EN", **ALWAYS[table], **wanted}


def euro_area(codes: list[str]) -> str | None:
    """Eurostat's newest code of the euro area. EA21 has today's 21 members; EA alone has the members of each time."""
    numbered = [c for c in codes if re.fullmatch(r"EA\d+", c)]
    return max(numbered, key=lambda c: int(c[2:]), default="EA" if "EA" in codes else None)


def parse(text: str, table: str) -> tuple[str, list[Row], list[str]]:
    """The time of the edition, every value of our figures and places, and the codes of the places that were left out.

    The answer is JSON-stat: one long list of values, numbered through all dimensions, the last one the fastest."""
    try:
        about = json.loads(text)
        names, sizes, values = about["id"], about["size"], about["value"]
        codes = [sorted(c := about["dimension"][n]["category"]["index"], key=c.__getitem__) for n in names]
        flags = about.get("status") or {}
        if [len(c) for c in codes] != sizes or names[-2:] != ["geo", "time"] or not isinstance(values, dict):
            raise ValueError("other dimensions")
        area = euro_area(codes[-2])
        places = {p.eurostat_code: p.eurostat_code for p in PLACES if p.eurostat_code != "EA"} | {area: "EA"}
        out = []
        for i in (i for i in INDICATORS if i.table == table):
            fixed = {**ALWAYS[table], **i.line}
            # Dimensions that nobody asks about, such as the frequency, have one value.
            line = [[k for k in c if fixed.get(n, k) == k] for n, c in zip(names[:-2], codes[:-2], strict=True)]
            if any(len(c) != 1 for c in line):
                raise ValueError(f"not one line for {i.name}")
            at = 0
            for (code,), every in zip(line, codes[:-2], strict=True):
                at = at * len(every) + every.index(code)
            for (g, geo), (t, month) in itertools.product(enumerate(codes[-2]), enumerate(codes[-1])):
                key = str((at * len(codes[-2]) + g) * len(codes[-1]) + t)
                if geo in places and values.get(key) is not None:
                    out.append(
                        {
                            "indicator": i.name,
                            "eurostat_code": places[geo],
                            "month": month,
                            "value": str(values[key]),
                            "flag": flags.get(key),
                        }
                    )
        return str(about["updated"]), out, [c for c in codes[-2] if c not in places]
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"{WHAT} answered for {table} in an unknown format ({e}): {text[:200]!r}") from e


def fetch(http: httpx.Client, url: str, table: str, wait_s: float) -> tuple[str, list[Row], list[str]]:
    return parse(get_text(http, f"{url}/{table}", question(table), WHAT, wait_s), table)


__all__ = ["client", "fetch", "parse", "question"]
