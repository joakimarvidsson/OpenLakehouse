"""Pandera data contracts of the county tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import pa

_STATE = pa.Column(str, pa.Check.isin(sorted(STATES)), nullable=False)
_FIGURES = {
    "population": pa.Column(None, pa.Check.gt(0), nullable=True),
    "income_usd": pa.Column(float, pa.Check.ge(0), nullable=True),
    "income_per_person_usd": pa.Column(float, pa.Check.in_range(0, 5_000_000), nullable=True),
    "gdp_usd": pa.Column(float, pa.Check.ge(0), nullable=True),
}

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "level": pa.Column(str, pa.Check.isin(["country", "state", "county"]), nullable=False),
        "value": pa.Column(float, nullable=False),
    },
    unique=["measure", "place_code", "year"],
)
COUNTY_CONTRACT = pa.DataFrameSchema(
    {
        "county_code": pa.Column(str, pa.Check.str_matches(r"^\d{5}$"), nullable=False, unique=True),
        "place": pa.Column(str, nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["county", "combined", "part"]), nullable=False),
        "area_code": pa.Column(str, nullable=False),
        "state_code": _STATE,
    }
)
YEAR_CONTRACT = pa.DataFrameSchema(
    {"state_code": _STATE, **_FIGURES, "house_price_index": pa.Column(float, pa.Check.gt(0), nullable=True)},
    unique=["county_code", "year"],
)
STATE_CONTRACT = pa.DataFrameSchema({"state_code": _STATE, **_FIGURES}, unique=["state_code", "year"])
