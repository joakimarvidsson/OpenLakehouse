"""Download countries and their yearly figures from the World Bank's interface for the World Development Indicators.

It needs no key. The data is under CC BY 4.0: it may be used for anything when the source is named.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
from openlakehouse.pipelines.download import SourceError, ask, client, get_text

WHAT = "The World Bank's interface"
PAGE = 20_000
WDI = "2"  # the World Bank's number of the World Development Indicators
Row = dict[str, str | None]

COUNTRY_COLUMNS = (
    *("country_code", "iso2", "name", "region_code", "region", "income_group", "lending_group", "capital"),
    *("longitude", "latitude"),
)
INDICATOR_COLUMNS = ("indicator_code", "title", "definition", "origin")
VALUE_COLUMNS = ("indicator_code", "country_code", "iso2", "country", "year", "value", "status")


def pages(http: httpx.Client, url: str, wait_s: float, **query: str) -> Iterator[tuple[dict[str, Any], list[Any]]]:
    """The answer in pages: each is a list of what the page is, and its rows."""
    page = 1
    while True:
        text = get_text(http, url, {"format": "json", "per_page": str(PAGE), "page": str(page), **query}, WHAT, wait_s)
        try:
            about, rows = json.loads(text)
            last = int(about["pages"])
        except (ValueError, KeyError, TypeError) as e:
            raise SourceError(f"{WHAT} answered in an unknown format: {text[:200]!r}") from e
        yield about, rows or []
        if page >= last:
            return
        page += 1


def _text(value: Any) -> str | None:
    return str(value).strip() or None if value is not None else None


def countries(http: httpx.Client, url: str, wait_s: float) -> list[Row]:
    try:
        return [
            {
                "country_code": _text(c["id"]),
                "iso2": _text(c["iso2Code"]),
                "name": _text(c["name"]),
                "region_code": _text(c["region"]["id"]),
                "region": _text(c["region"]["value"]),
                "income_group": _text(c["incomeLevel"]["value"]),
                "lending_group": _text(c["lendingType"]["value"]),
                "capital": _text(c["capitalCity"]),
                "longitude": _text(c["longitude"]),
                "latitude": _text(c["latitude"]),
            }
            for _, rows in pages(http, f"{url}/country", wait_s)
            for c in rows
        ]
    except (KeyError, TypeError) as e:
        raise SourceError(f"{WHAT} describes countries in an unknown format: {e!r}") from e


def indicator(http: httpx.Client, url: str, code: str, wait_s: float) -> Row:
    """What a figure means, in the World Bank's words."""
    try:
        ((_, (i, *_)),) = pages(http, f"{url}/indicator/{code}", wait_s, source=WDI)
        return {
            "indicator_code": code,
            "title": _text(i["name"]),
            "definition": _text(i["sourceNote"]),
            "origin": _text(i["sourceOrganization"]),
        }
    except (KeyError, TypeError, ValueError) as e:
        raise SourceError(f"{WHAT} does not describe the figure {code}") from e


def values(http: httpx.Client, url: str, code: str, wait_s: float) -> tuple[str, list[Row]]:
    """The day of the edition, and every value of a figure. Years without a value are left out."""
    edition, out = "", []
    try:
        for about, rows in pages(http, f"{url}/country/all/indicator/{code}", wait_s, source=WDI):
            edition = str(about["lastupdated"])
            out += [
                {
                    "indicator_code": code,
                    "country_code": _text(r["countryiso3code"]),
                    "iso2": _text(r["country"]["id"]),
                    "country": _text(r["country"]["value"]),
                    "year": _text(r["date"]),
                    "value": _text(r["value"]),
                    "status": _text(r["obs_status"]),
                }
                for r in rows
                if r["value"] is not None
            ]
    except (KeyError, TypeError) as e:
        raise SourceError(f"{WHAT} gives values of {code} in an unknown format: {e!r}") from e
    return edition, out


__all__ = ["ask", "client", "countries", "indicator", "values"]
