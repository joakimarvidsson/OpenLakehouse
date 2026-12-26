"""Pandera data contracts of the weather tables (ADR-0011). Values that break a rule are set aside before, so a
failure here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_ID = pa.Check.str_matches(r"^US[WC]\d{8}$")


def _value(low: float, high: float) -> pa.Column:
    return pa.Column(float, pa.Check.in_range(low, high), nullable=True)


SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "location_id": pa.Column(str, _ID, nullable=False),
        "observed_on": pa.Column(nullable=False),
        "tmax_c": _value(-70, 60),
        "tmin_c": _value(-70, 60),
        "precipitation_mm": _value(0, 2000),
        "snowfall_mm": _value(0, 2500),
        "snow_depth_mm": _value(0, 12000),
        "wind_avg_ms": _value(0, 110),
    },
    unique=["location_id", "observed_on"],
    checks=[pa.Check(lambda df: ~(df["tmin_c"] > df["tmax_c"]), name="tmin_c <= tmax_c")],
)

LOCATION_CONTRACT = pa.DataFrameSchema(
    {
        "location_id": pa.Column(str, _ID, nullable=False, unique=True),
        "name": pa.Column(str, nullable=False),
        "city": pa.Column(str, nullable=False),
        "country": pa.Column(str, pa.Check.eq("United States"), nullable=False),
        "latitude": pa.Column(float, pa.Check.in_range(-90, 90), nullable=False),
        "longitude": pa.Column(float, pa.Check.in_range(-180, 180), nullable=False),
    }
)
