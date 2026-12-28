"""Pandera data contracts of the planet tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_TEXT = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_RANK = pa.Column(None, pa.Check.ge(1), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1850, 2100), nullable=False)


def _between(low: float, high: float, nullable: bool = False) -> pa.Column:
    return pa.Column(None, pa.Check.in_range(low, high), nullable=nullable)


ZONE = pa.DataFrameSchema({"zone_code": _TEXT, "zone": _TEXT, "latitude_from": _between(-90, 90)}, unique=["zone_code"])
TEMPERATURE_MONTH = pa.DataFrameSchema(
    {"zone_code": _TEXT, "warmer_than_1850_1900_c": _between(-15, 15), "warmest_rank": _RANK},
    unique=["zone_code", "surface", "month"],
)
TEMPERATURE_YEAR = pa.DataFrameSchema(
    {"zone_code": _TEXT, "year": _YEAR, "warmer_than_1850_1900_c": _between(-10, 10), "months": _between(1, 12)},
    unique=["zone_code", "surface", "year"],
)
GAS_MONTH = pa.DataFrameSchema(
    {"gas": pa.Column(str, pa.Check.isin(["CO2", "CH4", "N2O"]), nullable=False), "amount": _between(250, 5000)},
    unique=["gas", "zone_code", "month"],
)
ICE_MONTH = pa.DataFrameSchema(
    {"extent_million_km2": _between(0, 25), "area_million_km2": _between(0, 25, True), "smallest_rank": _RANK},
    unique=["zone_code", "month"],
)
SEA_LEVEL_MONTH = pa.DataFrameSchema({"rise_since_1993_mm": _between(-100, 1000)}, unique=["month"])
YEAR = pa.DataFrameSchema(
    {
        "year": pa.Column(None, pa.Check.in_range(1850, 2100), nullable=False, unique=True),
        "warmer_than_1850_1900_c": _between(-10, 10),
        "co2_ppm": _between(250, 1000, True),
    }
)
