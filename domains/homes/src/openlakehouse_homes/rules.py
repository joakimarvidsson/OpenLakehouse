"""Pandera data contracts of the tables of new homes (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_PCT = pa.Column(None, pa.Check.in_range(0, 100), nullable=True)
_STATE = {"state_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)}
_COUNTY = {
    "county_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False),
    "county": pa.Column(str, pa.Check.str_matches(r"^\S.*\S, [A-Z]"), nullable=False),
    **_STATE,
}
_PLACE = {"county": (_COUNTY, ["county_code"]), "state": (_STATE, ["state_code"]), "usa": ({}, [])}
_FIGURES = {
    **{name: _COUNT for name in ("homes", "single_homes", "homes_2_to_4", "apartments", "buildings", "value_usd")},
    "apartments_pct": _PCT,
    "estimated_pct": _PCT,
}


def by_year(area: str) -> pa.DataFrameSchema:
    columns, key = _PLACE[area]
    year = {"year": pa.Column(None, pa.Check.in_range(1980, 2100), nullable=False)}
    return pa.DataFrameSchema({**columns, **year, **_FIGURES}, unique=[*key, "year"])


def so_far(area: str) -> pa.DataFrameSchema:
    columns, key = _PLACE[area]
    return pa.DataFrameSchema(
        {**columns, "month_end": pa.Column(None, nullable=False), **_FIGURES}, unique=[*key, "month_end"]
    )
