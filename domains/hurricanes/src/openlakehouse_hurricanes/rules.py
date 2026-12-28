"""Pandera data contracts of the hurricanes tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import BASINS

_STORM = pa.Column(str, pa.Check.str_matches(r"^(AL|EP|CP)\d{6}$"), nullable=False)
_BASIN = pa.Column(str, pa.Check.isin([code for code, _, _ in BASINS]), nullable=False)
_CATEGORY = pa.Column(None, pa.Check.in_range(0, 5), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_LAT = pa.Column(None, pa.Check.in_range(0, 90), nullable=False)
_LON = pa.Column(None, pa.Check.in_range(-180, 180), nullable=False)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=False)

BASIN = pa.DataFrameSchema({"basin_code": _BASIN}, unique=["basin_code"])
STORMS = pa.DataFrameSchema(
    {"storm_id": _STORM, "basin_code": _BASIN, "category": _CATEGORY, "energy": _COUNT, "places_hit": _COUNT},
    unique=["storm_id"],
)
TRACK = pa.DataFrameSchema(
    {"storm_id": _STORM, "category": _CATEGORY, "latitude": _LAT, "longitude": _LON},
    unique=["storm_id", "observed_at"],
)
LANDFALL = pa.DataFrameSchema(
    {
        "storm_id": _STORM,
        "category": _CATEGORY,
        "place": pa.Column(str, nullable=False),
        "country_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{3}$"), nullable=False),
        "latitude": _LAT,
        "longitude": _LON,
    },
    unique=["storm_id", "landfall_no"],
)
SEASON = pa.DataFrameSchema(
    {"basin_code": _BASIN, "named_storms": _COUNT, "hurricanes": _COUNT, "energy": _COUNT},
    unique=["basin_code", "season"],
)
STATE = pa.DataFrameSchema({"state_code": _STATE, "hurricanes": _COUNT}, unique=["state_code"])
