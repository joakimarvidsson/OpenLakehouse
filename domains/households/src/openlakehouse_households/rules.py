"""Pandera data contracts of the tables of how Americans live (ADR-0011). A failure stops the run, and Gold stays as it
was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_CHECKS = {
    "count": pa.Check.ge(0),
    "usd": pa.Check.in_range(0, 5_000_000),
    "pct": pa.Check.in_range(0, 100),
    "number": pa.Check.in_range(0, 200),
}
_FIGURES = {f.name: pa.Column(None, _CHECKS[f.kind], nullable=f.name != "population") for f in sql.FIGURES}
_NAME = pa.Column(str, pa.Check.str_matches(r"^\S.*\S, [A-Z]"), nullable=False)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)
_PLACE = {
    "usa": {},
    "state": {"state_code": _STATE, "state": pa.Column(str, nullable=False)},
    "county": {
        "county_code": pa.Column(str, pa.Check.str_matches(r"^\d{5}$"), nullable=False),
        "county": pa.Column(str, nullable=False),
        "state_code": _STATE,
    },
    "city": {
        "city_code": pa.Column(str, pa.Check.str_matches(r"^\d{7}$"), nullable=False),
        "city": _NAME,
        "state_code": _STATE,
    },
    "metro": {"metro_code": pa.Column(str, pa.Check.str_matches(r"^\d{5}$"), nullable=False), "metro": _NAME},
}


def contract(area: str) -> pa.DataFrameSchema:
    year = {"year": pa.Column(None, pa.Check.in_range(2021, 2100), nullable=False)}
    key = [f"{area}_code", "year"] if area != "usa" else ["year"]
    return pa.DataFrameSchema({**_PLACE[area], **year, **_FIGURES}, unique=key)
