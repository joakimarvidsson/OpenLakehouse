"""Pandera data contracts of the flight tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_AIRPORT = pa.Column(str, pa.Check.str_matches(r"^[A-Z0-9]{3}$"), nullable=False)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=False)

FLIGHT_CONTRACT = pa.DataFrameSchema(
    {
        "airline_code": pa.Column(str, nullable=False),
        "origin_code": _AIRPORT,
        "destination_code": _AIRPORT,
        "distance_km": pa.Column(float, pa.Check.in_range(1, 20_000), nullable=False),
        "departure_hour": pa.Column(None, pa.Check.in_range(0, 23), nullable=False),
        "cancellation_reason": pa.Column(
            str, pa.Check.isin(["airline", "weather", "air traffic", "security"]), nullable=True
        ),
    },
    unique=["airline_code", "flight_number", "origin_code", "destination_code", "scheduled_departure"],
)
AIRPORT_CONTRACT = pa.DataFrameSchema(
    {
        "airport_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z0-9]{3}$"), nullable=False, unique=True),
        "current_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z0-9]{3}$"), nullable=False),
        "city": pa.Column(str, nullable=False),
        "country_code": pa.Column(str, pa.Check.str_matches(r"^[A-Z]{3}$"), nullable=False),
        "latitude": pa.Column(float, pa.Check.in_range(-90, 90), nullable=True),
        "longitude": pa.Column(float, pa.Check.in_range(-180, 180), nullable=True),
    }
)
FACT_CONTRACT = pa.DataFrameSchema(
    {"flights": pa.Column(None, pa.Check.gt(0), nullable=False), "on_time_pct": _SHARE, "cancelled_pct": _SHARE}
)
