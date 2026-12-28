"""Pandera data contracts of the population tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .source import KINDS

_AREA = pa.Column(None, pa.Check.ge(1), nullable=False)
_NAME = pa.Column(str, pa.Check.str_length(min_value=2), nullable=False)
_KIND = pa.Column(str, pa.Check.isin(list(KINDS.values())), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1950, 2100), nullable=False)


def _between(low: float, high: float, nullable: bool = True) -> pa.Column:
    return pa.Column(None, pa.Check.in_range(low, high), nullable=nullable)


AREA = pa.DataFrameSchema({"area_code": _AREA, "area": _NAME, "kind": _KIND}, unique=["area_code"])
AREA_YEAR = pa.DataFrameSchema(
    {
        "area_code": _AREA,
        "year": _YEAR,
        "area": _NAME,
        "population": _between(0, 3e10, False),
        "births_per_woman": _between(0, 12),
        "life_expectancy": _between(5, 110),
        "median_age": _between(5, 80),
        "aged_65_pct": _between(0, 100),
    },
    unique=["area_code", "year"],
)
AGE_YEAR = pa.DataFrameSchema(
    {
        "area_code": _AREA,
        "year": _YEAR,
        "age_from": _between(0, 100, False),
        "people": _between(0, 5e9, False),
        "pct": _between(0, 100),
    },
    unique=["area_code", "year", "age_from"],
)
SCENARIO = pa.DataFrameSchema(
    {"area_code": _AREA, "year": _YEAR, "population": _between(0, 1e11, False)},
    unique=["area_code", "scenario", "year"],
)
SUMMARY = pa.DataFrameSchema(
    {"area_code": _AREA, "area": _NAME, "peak_year": _YEAR, "population_now": _between(0, 3e10, False)},
    unique=["area_code"],
)
