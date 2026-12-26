"""Pandera data contracts of the crypto tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

_PRICE = [pa.Check.gt(0)]

CANDLES_CONTRACT = pa.DataFrameSchema(
    {
        "coin": pa.Column(str, nullable=False),
        "trade_date": pa.Column(nullable=False),
        **{c: pa.Column(float, _PRICE, nullable=False) for c in ("open", "high", "low", "close")},
        "volume": pa.Column(float, pa.Check.ge(0), nullable=False),
    },
    unique=["coin", "trade_date"],
    checks=[pa.Check(lambda df: df["high"] >= df["low"], name="high >= low")],
)

FUNDING_CONTRACT = pa.DataFrameSchema(
    {
        "coin": pa.Column(str, nullable=False),
        "hour": pa.Column(nullable=False),
        "funding_rate": pa.Column(float, pa.Check.in_range(-0.0401, 0.0401), nullable=False),
    },
    unique=["coin", "hour"],
)

FACT_CONTRACT = pa.DataFrameSchema(
    {
        "coin": pa.Column(str, nullable=False),
        "trade_date": pa.Column(nullable=False),
        "close": pa.Column(float, _PRICE, nullable=False),
        "return_1d": pa.Column(float, pa.Check.gt(-1), nullable=True),
        "volatility_30d": pa.Column(float, pa.Check.ge(0), nullable=True),
    },
    unique=["coin", "trade_date"],
)
