"""Download the Commodity Price Data ("Pink Sheet") of the World Bank: a workbook with monthly prices since 1960.

Its address changes with the edition, so it is read from the page that links to it. The page says that the data is under
the licence CC BY 4.0, which allows any use when the source is named.
"""

from __future__ import annotations

import io
import re
import zipfile
from html import unescape
from typing import NamedTuple
from urllib.parse import urljoin

import httpx
import openpyxl
from openlakehouse.pipelines.download import SourceError, ask, client

FILE = "CMO-Historical-Data-Monthly.xlsx"
SERVICE = "The World Bank's page of commodity prices"
Row = dict[str, str | None]


class Edition(NamedTuple):
    updated: str  # "December 02, 2026"
    url: str
    prices: list[Row]
    descriptions: list[str]


def _text(cell: object) -> str | None:
    return None if cell is None else str(cell).strip() or None


def parse(body: bytes, url: str) -> Edition:
    """One row for each series and month, as delivered. A month without a price has "…" in the workbook."""
    try:
        book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
        sheet = [[_text(c) for c in row] for row in book["Monthly Prices"].iter_rows(values_only=True)]
        described = [[_text(c) for c in row] for row in book["Description"].iter_rows(values_only=True, max_col=2)]
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise SourceError(f"The World Bank's file is not the workbook that this pipeline knows: {e}") from e
    dated = next((m for row in sheet[:8] if row and (m := re.match(r"Updated on (.+)", row[0] or ""))), None)
    first = next((i for i, row in enumerate(sheet) if row and re.fullmatch(r"\d{4}M\d{2}", row[0] or "")), 0)
    if not dated or first < 2:
        raise SourceError("The World Bank's workbook has another layout than this pipeline knows")
    # Two asterisks point to a footnote about a changed series.
    names = [re.sub(r"[\s*]+$", "", n) if n else None for n in sheet[first - 2]]
    units = sheet[first - 1]
    prices: list[Row] = [
        {"series": name, "unit": unit, "month": row[0], "price": price}
        for row in sheet[first:]
        if row and row[0]
        for name, unit, price in list(zip(names, units, row, strict=False))[1:]
        if name
    ]
    return Edition(dated[1], url, prices, [t for row in described if len(row) > 1 and (t := row[1])])


def fetch(url: str, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0) -> Edition:
    """The newest edition. ``url`` is the page that links to the workbook, or the workbook itself at a mirror."""
    with client(transport) as http:
        if not url.endswith(".xlsx"):
            page = ask(http, url, SERVICE, wait_s, follow_redirects=True).text
            link = re.search(rf'href="([^"]*{re.escape(FILE)})"', page)
            if not link:
                raise SourceError(f"{SERVICE} has no link to {FILE} any more")
            url = urljoin(url, unescape(link[1]))
        return parse(ask(http, url, SERVICE, wait_s, follow_redirects=True).content, url)
