"""Pandera data contracts of the climate tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_YEAR = pa.Column(None, pa.Check.in_range(1895, 2100), nullable=False)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)
_COUNTY = {
    "county_code": pa.Column(str, pa.Check.str_matches(r"^[0-9]{5}$"), nullable=False),
    "county": pa.Column(str, pa.Check.str_length(min_value=3), nullable=False),
    "state_code": _STATE,
}
_DEGREES = pa.Column(float, pa.Check.in_range(-50, 60), nullable=False)
_DIFFERENCE = pa.Column(float, pa.Check.in_range(-25, 25), nullable=False)
_RAIN = pa.Column(float, pa.Check.ge(0), nullable=False)
_FIGURES = {
    "year": _YEAR,
    "temperature_c": _DEGREES,
    "warmer_by_c": _DIFFERENCE,
    "high_c": _DEGREES,
    "low_c": _DEGREES,
    "precipitation_mm": _RAIN,
}
_INDEX = {"drought_index": pa.Column(float, pa.Check.in_range(-20, 20), nullable=True)}
_MONTH = {**_FIGURES, **_INDEX, "soil": pa.Column(str, pa.Check.isin(sql.SOIL), nullable=True)}
_MONTHS = {"months": pa.Column(None, pa.Check.in_range(1, 12), nullable=False)}
_YEARLY = {
    **_FIGURES,
    **_INDEX,
    **_MONTHS,
    "drought_months": pa.Column(None, pa.Check.in_range(0, 12), nullable=True),
}
_USA = {**_FIGURES, "dry_counties_pct": pa.Column(float, pa.Check.in_range(0, 100), nullable=False)}

COUNTY_MONTH = pa.DataFrameSchema({**_COUNTY, **_MONTH}, unique=["county_code", "month"])
COUNTY_YEAR = pa.DataFrameSchema({**_COUNTY, **_YEARLY}, unique=["county_code", "year"])
STATE_MONTH = pa.DataFrameSchema({"state_code": _STATE, **_MONTH}, unique=["state_code", "month"])
STATE_YEAR = pa.DataFrameSchema({"state_code": _STATE, **_YEARLY}, unique=["state_code", "year"])
USA_MONTH = pa.DataFrameSchema(_USA, unique=["month"])
USA_YEAR = pa.DataFrameSchema({**_USA, **_MONTHS}, unique=["year"])
COUNTY = pa.DataFrameSchema(
    {
        **_COUNTY,
        "normal_temperature_c": _DEGREES,
        "normal_precipitation_mm": _RAIN,
        "warming_c_per_decade": pa.Column(float, pa.Check.in_range(-2, 3), nullable=True),
        "warmer_than_last_century_c": pa.Column(float, pa.Check.in_range(-5, 8), nullable=True),
    },
    unique=["county_code"],
)
