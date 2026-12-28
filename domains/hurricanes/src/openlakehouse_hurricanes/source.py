"""Download the tracks of the National Hurricane Center: public domain, without a key.

HURDAT2, the record of all past seasons, is one file for the Atlantic and one for the Pacific. The Center writes them
anew in spring, with the date in the name. The storms of the seasons since then are small files of the forecasters
(ATCF, "best tracks"), which the Center still corrects."""

from __future__ import annotations

import re
from typing import NamedTuple

import httpx
from openlakehouse.pipelines.download import SourceError, get_text, listing

WHO = "the National Hurricane Center"
_PAST = re.compile(r"^hurdat2-(nepac-|atl-)?\d{4}-(\d{4})-.*\.txt$")
_BEST = re.compile(r"^b(?:al|ep|cp)[0-4]\d(\d{4})\.dat$")  # 50 to 99 are tests and storms that may form
_HEAD = re.compile(r"^(AL|EP|CP)(\d{2})(\d{4})$")
MISSING = {"-999", "-99", ""}
COLUMNS = (
    "file",
    "changed",
    "storm_id",
    "name",
    "observed_at",
    "record",
    "status",
    "latitude",
    "longitude",
    "wind",
    "pressure",
)


class File(NamedTuple):
    name: str
    url: str
    changed: str


def newest(http: httpx.Client, past_url: str, recent_url: str, wait_s: float = 1.0) -> list[File]:
    """HURDAT2 for both oceans, and the storms of the seasons that are not in it yet."""
    found: dict[bool, list[tuple[int, str, str]]] = {False: [], True: []}
    for name, when in listing(http, past_url, WHO, wait_s).items():
        if m := _PAST.match(name):
            found[m[1] == "nepac-"].append((int(m[2]), when, name))
    if not all(found.values()):
        raise SourceError(f"The list of files of {WHO} has no HURDAT2 for both oceans any more")
    # The Center corrects a season during the year. The dates in the names have several forms, so the list decides.
    out, last = [], []
    for files in found.values():
        year, when, name = max(files)
        out.append(File(name, f"{past_url}/{name}", when))
        last.append(year)
    for name, when in sorted(listing(http, recent_url, WHO, wait_s).items()):
        if (m := _BEST.match(name)) and int(m[1]) > min(last):
            out.append(File(name, f"{recent_url}/{name}", when))
    return out


def _hurdat(text: str) -> list[tuple[str, ...]]:
    """A line for each storm, and then as many lines as it says, one for each time."""
    out, head, left = [], ("", ""), 0
    for n, line in enumerate(text.splitlines(), 1):
        p = [x.strip() for x in line.split(",")]
        if left == 0:
            if not line.strip():
                continue
            if len(p) < 3 or not _HEAD.match(p[0]) or not p[2].isdigit():
                raise SourceError(f"line {n} should be the first of a storm: {line[:60]}")
            head, left = (p[0], p[1]), int(p[2])
            continue
        if len(p) < 8 or len(p[0]) != 8 or len(p[1]) != 4:
            raise SourceError(f"line {n} is no place of {head[0]}: {line[:60]}")
        out.append((*head, f"{p[0]}{p[1]}", *p[2:8]))
        left -= 1
    if left:
        raise SourceError(f"{left} lines are missing at the end")
    return out


def _tenths(value: str) -> str:
    return f"{int(value[:-1]) / 10:.1f}{value[-1]}"


def _best(text: str) -> list[tuple[str, ...]]:
    """One line for each time and wind radius. The first of each time has all that is read here."""
    out: dict[str, tuple[str, ...]] = {}
    names = []
    for n, line in enumerate(text.splitlines(), 1):
        p = [x.strip() for x in line.split(",")]
        if not line.strip() or (len(p) > 4 and p[4] != "BEST"):
            continue
        if len(p) < 11 or len(p[2]) != 10 or not p[6][:-1].isdigit() or not p[7][:-1].isdigit():
            raise SourceError(f"line {n} is no place of a storm: {line[:60]}")
        if len(p) > 27 and p[27] and not p[27].startswith(("INVEST", "GENESIS")):
            names.append(p[27])
        minute = p[3] if p[3].isdigit() else "00"
        pressure = "" if p[9] == "0" else p[9]
        out.setdefault(
            f"{p[2]}{minute}",
            (f"{p[0]}{p[1]}", "", f"{p[2]}{minute}", "", p[10], _tenths(p[6]), _tenths(p[7]), p[8], pressure),
        )
    if not out:
        raise SourceError("it is empty")
    # A storm has a number in words at first, and later its name.
    name = names[-1] if names else "UNNAMED"
    return [(row[0], name, *row[2:]) for row in out.values()]


def read(http: httpx.Client, file: File, wait_s: float = 1.0) -> list[tuple[str | None, ...]]:
    """The places of the storms of a file, as delivered, in the order of ``COLUMNS``."""
    text = get_text(http, file.url, {}, f"{file.name} of {WHO}", wait_s)
    try:
        if file.name.startswith("hurdat2"):
            rows = _hurdat(text)
        else:
            year = file.name[5:9]
            rows = [(f"{r[0]}{year}", *r[1:]) for r in _best(text)]
    except (SourceError, ValueError, IndexError) as e:
        raise SourceError(f"{file.name} of {WHO} has another form than before: {e}") from e
    return [(file.name, file.changed, *(None if v in MISSING else v for v in row)) for row in rows]
