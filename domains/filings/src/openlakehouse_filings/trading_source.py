"""Download the SEC's daily trading activity of each US stock and exchange-traded fund: one file for each quarter since
2012. The SEC wants to know who asks (``OLH_SEC_CONTACT``)."""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from typing import Any, NamedTuple

import httpx
import pyarrow as pa
from openlakehouse.pipelines.download import SourceError, ask
from pyarrow import csv

WHAT = "the SEC's trading activity"
FOLDER = "files/opa/data/market-structure/metrics-individual-security"
COLUMNS = (
    "date",
    "security",
    "ticker",
    "mcaprank",
    "turnrank",
    "volatilityrank",
    "pricerank",
    "cancels",
    "littrades",
    "oddlots",
    "tradesforoddlots",
    "hidden",
    "tradesforhidden",
    "ordervol",
    "litvol",
    "oddlotvol",
    "tradevolforoddlots",
    "hiddenvol",
    "tradevolforhidden",
)
NAMES = "files/company_tickers_exchange.json"
VOLUMES = tuple(c for c in COLUMNS if "vol" in c and c != "volatilityrank")
Quarter = tuple[int, int]


class Edition(NamedTuple):
    digest: str  # of the file, so that the same one is not stored twice
    rows: pa.Table


def before(quarter: Quarter) -> Quarter:
    year, q = quarter
    return (year, q - 1) if q > 1 else (year - 1, 4)


def read(body: bytes, name: str) -> pa.Table:
    """The rows as delivered, as text. ``unit`` says how many shares one of a volume is, from the names of the
    columns, such as LitVol('000)."""
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            (inside,) = [n for n in z.namelist() if n.lower().endswith(".csv")]
            text = z.read(inside)
    except (zipfile.BadZipFile, ValueError) as e:
        raise SourceError(f"{WHAT}: {name} is not a folder with one table") from e
    header = text[: text.find(b"\n")].decode("utf-8-sig", "replace")
    delivered = next(csv.open_csv(io.BytesIO(text[: text.find(b"\n") + 1] * 2))).column_names
    known = {re.sub(r"[^a-z]", "", c.lower()): c for c in delivered}
    if missing := [c for c in COLUMNS if c not in known]:
        raise SourceError(f"{WHAT}: {name} has no column {', '.join(missing)}: {header[:300]}")
    thousands = {c for c in VOLUMES if "000" in known[c]}
    if thousands and thousands != set(VOLUMES):
        raise SourceError(f"{WHAT}: {name} counts volumes in different units: {header[:300]}")
    try:
        rows = csv.read_csv(
            io.BytesIO(text),
            convert_options=csv.ConvertOptions(
                include_columns=[known[c] for c in COLUMNS],
                column_types={known[c]: pa.string() for c in COLUMNS},
                strings_can_be_null=True,
                null_values=[""],
            ),
        )
    except ValueError as e:  # Arrow's errors are ValueErrors
        raise SourceError(f"{WHAT}: {name} cannot be read: {str(e)[:300]}") from e
    return rows.rename_columns(list(COLUMNS)).append_column(
        "unit", pa.repeat("1000" if thousands else "1", rows.num_rows)
    )


def fetch(http: httpx.Client, url: str, quarter: Quarter, wait_s: float = 1.0) -> Edition | None:
    """A quarter, or nothing where it is not published."""
    name = "individual_security_{}_q{}.zip".format(*quarter)
    r = ask(http, f"{url.rstrip('/')}/{FOLDER}/{name}", WHAT, wait_s, (200, 404), follow_redirects=True)
    if r.status_code == 404:
        return None
    return Edition(hashlib.sha256(r.content).hexdigest(), read(r.content, name))


def names(http: httpx.Client, url: str, wait_s: float = 1.0) -> list[dict[str, str | None]]:
    """The company behind each ticker symbol of today, as text."""
    text = ask(http, f"{url.rstrip('/')}/{NAMES}", WHAT, wait_s, follow_redirects=True).text
    fields = ("cik", "name", "ticker", "exchange")
    try:
        body: dict[str, Any] = json.loads(text)
        at = [body["fields"].index(f) for f in fields]
        rows = [[r[i] for i in at] for r in body["data"]]
    except (ValueError, KeyError, TypeError, IndexError) as e:
        raise SourceError(f"{WHAT}: the list of ticker symbols has another format: {text[:200]!r}") from e
    return [{f: None if v is None else str(v) for f, v in zip(fields, r, strict=True)} for r in rows]
