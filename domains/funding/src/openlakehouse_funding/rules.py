"""Pandera data contracts of the tables of hedge funds and funding markets (ADR-0011). A failure stops the run before
Gold is written."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import ASSET_CLASSES, INVESTORS, LENDERS, MONEY_FUND_ASSETS, REPO_MARKETS, REPO_PARTS, STRATEGIES, STRESS

_AMOUNT = pa.Column(float, pa.Check.ge(0), nullable=True)
_SHARE = pa.Column(float, pa.Check.in_range(0, 100), nullable=True)
_CHANGE = pa.Column(float, pa.Check.in_range(-100, 1000), nullable=True)


def _fact(column: str, values: list[str], day: str, **others: pa.Column) -> pa.DataFrameSchema:
    return pa.DataFrameSchema(
        {column: pa.Column(str, pa.Check.isin(values), nullable=False), day: pa.Column(nullable=False), **others},
        unique=[column, day],
    )


STRATEGY_CONTRACT = _fact(
    "strategy_key",
    ["all", *(s[0] for s in STRATEGIES)],
    "quarter_end",
    funds=pa.Column(None, pa.Check.gt(0), nullable=True),
    gross_assets_usd=_AMOUNT,
    net_assets_usd=_AMOUNT,
    borrowing_usd=_AMOUNT,
    exposure_usd=_AMOUNT,
    leverage=pa.Column(float, pa.Check.in_range(1, 100), nullable=True),
    net_return_pct=_CHANGE,
)
EXPOSURE_CONTRACT = _fact(
    "asset_class",
    [a[1] for a in ASSET_CLASSES],
    "quarter_end",
    long_usd=_AMOUNT,
    short_usd=_AMOUNT,
    share_pct=_SHARE,
    top_10_funds_pct=_SHARE,
)
LENDER_CONTRACT = _fact("lender", [x[1] for x in LENDERS], "quarter_end", borrowing_usd=_AMOUNT, share_pct=_SHARE)
INVESTOR_CONTRACT = _fact("investor", [x[1] for x in INVESTORS], "quarter_end", share_pct=_SHARE)
STRESS_CONTRACT = _fact(
    "scenario", [x[1] for x in STRESS], "quarter_end", middle_fund_pct=_CHANGE, worst_20th_pct=_CHANGE
)
MONEY_FUND_CONTRACT = _fact(
    "asset", [x[1] for x in MONEY_FUND_ASSETS], "month_end", amount_usd=_AMOUNT, share_pct=_SHARE
)
REPO_CONTRACT = pa.DataFrameSchema(
    {
        "market_key": pa.Column(str, pa.Check.isin([m[0] for m in REPO_MARKETS]), nullable=False),
        "kind": pa.Column(str, pa.Check.isin(["total", "collateral", "term"]), nullable=False),
        "part": pa.Column(str, pa.Check.isin([p[2] for p in REPO_PARTS]), nullable=False),
        "day": pa.Column(nullable=False),
        "rate_pct": pa.Column(float, pa.Check.in_range(-5, 30), nullable=True),
        "volume_usd": _AMOUNT,
    },
    unique=["market_key", "kind", "part", "day"],
)
