"""Pandera data contracts for the markets tables (ADR-0011).

Silver rows must already satisfy these after quarantine and de-duplication, so any failure here is
a bug in the pipeline, not bad source data: Silver checks are blocking. Gold checks guard the
feature maths (ranges and nullability) and are blocking too.
"""

from __future__ import annotations

from openlakehouse.quality import pa

from .currencies import CURRENCIES

SILVER_CONTRACT = pa.DataFrameSchema(
    {
        "symbol": pa.Column(str, [pa.Check.str_matches(r"^[A-Z0-9.\-]{1,16}$")], nullable=False),
        "trade_date": pa.Column(nullable=False),
        "close": pa.Column(float, pa.Check.gt(0), nullable=False),
        "currency": pa.Column(str, pa.Check.isin(list(CURRENCIES)), nullable=False),
    },
    unique=["symbol", "trade_date"],
    checks=[pa.Check(lambda df: df["symbol"] == "EUR" + df["currency"], name="symbol is EUR and the currency")],
)

GOLD_FEATURES_CONTRACT = pa.DataFrameSchema(
    {
        "symbol": pa.Column(str, nullable=False),
        "trade_date": pa.Column(nullable=False),
        "close": pa.Column(float, pa.Check.gt(0), nullable=False),
        "ret_1d": pa.Column(float, pa.Check.gt(-1), nullable=True),
        "vol_20d": pa.Column(float, pa.Check.ge(0), nullable=True),
        "ret_1d_xs_rank": pa.Column(float, pa.Check.in_range(0, 1), nullable=True),
    },
    unique=["symbol", "trade_date"],
)
