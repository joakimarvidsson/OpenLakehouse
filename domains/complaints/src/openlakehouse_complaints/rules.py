"""Pandera data contracts of the complaints tables (ADR-0011). A failure stops the run before Gold is written."""

from __future__ import annotations

from openlakehouse.quality import pa

from .products import PRODUCTS

_PRODUCT = pa.Column(str, pa.Check.isin([*PRODUCTS, "other"]), nullable=False)
_COUNT = pa.Column(None, pa.Check.gt(0), nullable=False)
_PERCENT = pa.Column(float, pa.Check.in_range(0, 100), nullable=True)


def _fact(column: str) -> pa.DataFrameSchema:
    return pa.DataFrameSchema(
        {
            column: pa.Column(str, nullable=False),
            "product_key": _PRODUCT,
            "quarter_end": pa.Column(nullable=False),
            "complaints": _COUNT,
        },
        unique=[column, "product_key", "quarter_end"],
    )


COMPANY_CONTRACT = _fact("company")
STATE_CONTRACT = _fact("state_code")
ISSUE_CONTRACT = _fact("issue")
PRODUCT_CONTRACT = pa.DataFrameSchema(
    {
        "product_key": _PRODUCT,
        "quarter_end": pa.Column(nullable=False),
        "complaints": _COUNT,
        "share_pct": _PERCENT,
        "timely_pct": _PERCENT,
        "money_back_pct": _PERCENT,
        "other_relief_pct": _PERCENT,
    },
    unique=["product_key", "quarter_end"],
)
