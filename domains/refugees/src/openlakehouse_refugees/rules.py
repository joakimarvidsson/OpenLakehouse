"""Pandera data contracts of the refugee tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_TEXT = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_SHARE = pa.Column(None, pa.Check.in_range(0, 100), nullable=True)
_YEAR = pa.Column(None, pa.Check.in_range(1951, 2100), nullable=False)
_CODE = pa.Check.str_matches(r"^[A-Z]{3}$")

PAIR = pa.DataFrameSchema(
    {
        "year": _YEAR,
        "origin": _TEXT,
        "origin_code": pa.Column(str, _CODE, nullable=True),
        "asylum": _TEXT,
        "asylum_code": pa.Column(str, _CODE, nullable=True),
        "people_fled": _COUNT,
        "refugees": _COUNT,
        "asylum_seekers": _COUNT,
        "protection_rate_pct": _SHARE,
    },
    unique=["year", "origin", "asylum"],
)
COUNTRY_YEAR = pa.DataFrameSchema(
    {
        "country_code": pa.Column(str, _CODE, nullable=False),
        "year": _YEAR,
        "country": _TEXT,
        "fled_from": _COUNT,
        "hosted": _COUNT,
        "displaced_inside": _COUNT,
        "stateless": _COUNT,
        "protection_rate_pct": _SHARE,
    },
    unique=["country_code", "year"],
)
