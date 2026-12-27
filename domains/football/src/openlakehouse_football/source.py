"""Download the results of international football matches that Mart Jürisoo and others collect: CC0, without a key."""

from __future__ import annotations

import csv
import io
from importlib.resources import files

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask, client

WHO = "the list of international football results"
FILES = {
    "results": "date home_team away_team home_score away_score tournament city country neutral".split(),
    "goalscorers": "date home_team away_team team scorer minute own_goal penalty".split(),
    "shootouts": "date home_team away_team winner first_shooter".split(),
}


def load(http: httpx.Client, url: str, name: str, wait_s: float = 1.0) -> pa.Table:
    """The rows of a file as text, with their number. ``NA`` and nothing are both empty."""
    what = f"the file {name}.csv of {WHO}"
    text = ask(http, f"{url}/{name}.csv", what, wait_s, follow_redirects=True).content.decode("utf-8-sig", "replace")
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in FILES[name] if c not in (reader.fieldnames or ())]
    if missing:
        raise SourceError(f"T{what[1:]} has no column {', '.join(missing)}")
    rows = [
        {"row_number": i} | {c: None if row[c] in (None, "", "NA") else row[c].strip() for c in FILES[name]}
        for i, row in enumerate(reader, 1)
    ]
    if not rows:
        raise SourceError(f"T{what[1:]} is empty")
    return pa.Table.from_pylist(
        rows, schema=pa.schema([("row_number", pa.int32()), *((c, pa.string()) for c in FILES[name])])
    )


def countries() -> list[dict[str, str]]:
    """Teams and the code of the country in ``gld_countries.dim_country``. Regions and former countries have none."""
    return list(csv.DictReader((files(__package__) / "countries.csv").read_text("utf-8").splitlines()))


__all__ = ["FILES", "SourceError", "client", "countries", "load"]
