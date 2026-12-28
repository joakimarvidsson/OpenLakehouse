"""Pandera data contracts of the space tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .transforms import KINDS

_NAME = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_KIND = pa.Column(str, pa.Check.isin(list(KINDS.values())), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1957, 2100), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_PCT = pa.Column(None, pa.Check.in_range(0, 100), nullable=True)

SITE = pa.DataFrameSchema(
    {
        "site_code": _NAME,
        "launch_site": _NAME,
        "latitude": pa.Column(None, pa.Check.in_range(-90, 90), nullable=True),
        "longitude": pa.Column(None, pa.Check.in_range(-180, 180), nullable=True),
        "launches": pa.Column(None, pa.Check.ge(1), nullable=False),
    },
    unique=["site_code"],
)
ROCKET = pa.DataFrameSchema({"rocket": _NAME, "rocket_family": _NAME, "success_pct": _PCT}, unique=["rocket"])
OPERATOR = pa.DataFrameSchema({"operator_code": _NAME, "operator": _NAME, "country": _NAME}, unique=["operator_code"])
LAUNCH = pa.DataFrameSchema(
    {
        "launch_id": _NAME,
        "year": _YEAR,
        "rocket": _NAME,
        "country": _NAME,
        "satellites": _COUNT,
        "payload_kg": pa.Column(None, pa.Check.in_range(0, 500_000), nullable=True),
    },
    unique=["launch_id"],
)
OBJECT = pa.DataFrameSchema({"object_id": _NAME, "kind": _KIND, "country": _NAME}, unique=["object_id"])
ORBIT_YEAR = pa.DataFrameSchema(
    {"year": _YEAR, "kind": _KIND, "added": _COUNT, "gone": _COUNT, "in_orbit": _COUNT}, unique=["year", "kind"]
)
COUNTRY_YEAR = pa.DataFrameSchema(
    {"country": _NAME, "year": _YEAR, "launches": _COUNT, "pct_of_world": _PCT}, unique=["country", "year"]
)
COUNTRY = pa.DataFrameSchema({"country": _NAME, "launches": _COUNT, "active_satellites": _COUNT}, unique=["country"])
