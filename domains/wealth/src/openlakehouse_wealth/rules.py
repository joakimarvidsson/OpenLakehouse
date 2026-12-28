"""Pandera data contracts of the wealth tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import GROUPS, ITEMS

_GROUP = pa.Column(str, pa.Check.isin([g.code for g in GROUPS]), nullable=False)
_ITEM = pa.Column(str, pa.Check.isin([i.code for i in ITEMS]), nullable=False)
_SHARE = pa.Column(None, pa.Check.in_range(-1, 100.001), nullable=False)
_SOME = pa.Column(None, pa.Check.gt(0), nullable=False)

GROUP = pa.DataFrameSchema({"group_code": _GROUP}, unique=["group_code"])
ITEM = pa.DataFrameSchema({"item_code": _ITEM}, unique=["item_code"])
SUMMARY = pa.DataFrameSchema(
    {"group_code": _GROUP, "households": _SOME, "share_of_net_worth_pct": _SHARE, "assets_usd": _SOME},
    unique=["group_code"],
)
QUARTER = pa.DataFrameSchema(
    {
        "group_code": _GROUP,
        "households": _SOME,
        "assets_usd": _SOME,
        "share_of_net_worth_pct": _SHARE,
        "share_of_households_pct": pa.Column(None, pa.Check.in_range(0, 100.001), nullable=False),
        "share_of_all_stocks_pct": _SHARE,
    },
    unique=["group_code", "quarter_end"],
)
HOLDING = pa.DataFrameSchema(
    {"group_code": _GROUP, "item_code": _ITEM, "value_usd": pa.Column(None, nullable=False)},
    unique=["group_code", "item_code", "quarter_end"],
)
