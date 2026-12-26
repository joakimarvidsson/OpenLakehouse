"""Pandera data contracts of the agriculture tables (ADR-0011). Rows that break a rule are set aside before, so a
failure here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_KEY = {
    "product_code": pa.Column(str, nullable=False),
    "country_code": pa.Column(str, nullable=False),
    "market_year": pa.Column(int, pa.Check.in_range(1900, 2100), nullable=False),
}
_UNIQUE = ["product_code", "country_code", "market_year"]
_AMOUNT = pa.Check.ge(0)

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        **_KEY,
        **{c: pa.Column(float, _AMOUNT, nullable=False) for c in ("production_t", "imports_t", "exports_t")},
        **{c: pa.Column(float, _AMOUNT, nullable=True) for c in ("beginning_stocks_t", "ending_stocks_t", "area_ha")},
    },
    unique=_UNIQUE,
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        **_KEY,
        "production_t": pa.Column(float, _AMOUNT, nullable=False),
        "share_of_world_production": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
        "stocks_to_use": pa.Column(float, _AMOUNT, nullable=True),
        "production_change": pa.Column(float, pa.Check.ge(-1), nullable=True),
    },
    unique=_UNIQUE,
)
