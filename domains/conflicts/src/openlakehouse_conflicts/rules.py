"""Pandera data contracts of the conflict tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .transforms import KINDS

_TEXT = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_KIND = pa.Column(str, pa.Check.isin(list(KINDS.values())), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1989, 2100), nullable=False)
_CODE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{3}$"), nullable=False)

EVENT = pa.DataFrameSchema(
    {
        "event_id": pa.Column(None, nullable=False, unique=True),
        "year": _YEAR,
        "kind": _KIND,
        "country_code": _CODE,
        "parties": _TEXT,
        "latitude": pa.Column(None, pa.Check.in_range(-90, 90), nullable=True),
        "longitude": pa.Column(None, pa.Check.in_range(-180, 180), nullable=True),
        "deaths": _COUNT,
    },
    checks=pa.Check(lambda d: d["date_start"] <= d["date_end"], name="starts before it ends"),
)
COUNTRY_YEAR = pa.DataFrameSchema(
    {"country_code": _CODE, "country": _TEXT, "year": _YEAR, "kind": _KIND, "events": _COUNT, "deaths": _COUNT},
    unique=["country_code", "year", "kind"],
)
PARTIES = pa.DataFrameSchema(
    {"parties_id": pa.Column(None, nullable=False, unique=True), "parties": _TEXT, "kind": _KIND, "deaths": _COUNT}
)
PARTIES_YEAR = pa.DataFrameSchema(
    {"parties_id": pa.Column(None, nullable=False), "year": _YEAR, "deaths": _COUNT}, unique=["parties_id", "year"]
)
