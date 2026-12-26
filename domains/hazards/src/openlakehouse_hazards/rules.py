"""Pandera data contracts of the tables of storms and earthquakes (ADR-0011). A failure stops the run before Gold is
written."""

from __future__ import annotations

from openlakehouse.quality import pa

from .transforms import KINDS

_KIND = pa.Column(str, pa.Check.isin([*KINDS, "Other"]), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_USD = pa.Column(float, pa.Check.in_range(0, 5e11), nullable=True)

PLACE_CONTRACT = pa.DataFrameSchema(
    {
        "place_code": pa.Column(str, nullable=False),
        "place": pa.Column(str, nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["county", "state", "territory", "sea area", "country", "ocean"])),
    },
    unique=["place_code"],
)
STORM_CONTRACT = pa.DataFrameSchema(
    {
        "storm_id": pa.Column(None, nullable=False),
        "place_code": pa.Column(str, nullable=False),
        "kind": _KIND,
        "began_at": pa.Column(nullable=False),
        "deaths": _COUNT,
        "indirect_deaths": _COUNT,
        "injuries": _COUNT,
        "property_damage_usd": _USD,
        "crop_damage_usd": _USD,
    },
    unique=["storm_id"],
)
QUAKE_CONTRACT = pa.DataFrameSchema(
    {
        "earthquake_id": pa.Column(str, nullable=False),
        "happened_at": pa.Column(nullable=False),
        "magnitude": pa.Column(float, pa.Check.in_range(4.4, 10), nullable=False),
        "latitude": pa.Column(float, pa.Check.in_range(-90, 90), nullable=False),
        "longitude": pa.Column(float, pa.Check.in_range(-180, 180), nullable=False),
        "place_code": pa.Column(str, nullable=False),
    },
    unique=["earthquake_id"],
)
MONTH_CONTRACT = pa.DataFrameSchema(
    {
        "place_code": pa.Column(str, nullable=False),
        "month_end": pa.Column(nullable=False),
        "kind": _KIND,
        "storms": pa.Column(None, pa.Check.ge(1), nullable=False),
        "damage_usd": _USD,
    },
    unique=["place_code", "month_end", "kind"],
)
