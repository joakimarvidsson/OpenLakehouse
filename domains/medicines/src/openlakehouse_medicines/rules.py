"""Pandera data contracts of the medicine tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

_TEXT = pa.Column(str, pa.Check.str_length(min_value=1), nullable=False)
_PRICE = pa.Column(None, pa.Check.gt(0), nullable=False)
_KIND = pa.Column(str, pa.Check.isin(["Brand", "Generic"]), nullable=False)
_UNIT = pa.Column(str, pa.Check.isin(["piece", "milliliter", "gram"]), nullable=False)
_CHANGE = pa.Column(None, pa.Check.gt(-100), nullable=True)

MEDICINE = pa.DataFrameSchema(
    {
        "medicine": _TEXT,
        "name": _TEXT,
        "kind": _KIND,
        "unit": _UNIT,
        "price_usd": _PRICE,
        "generic_price_usd": pa.Column(None, pa.Check.gt(0), nullable=True),
        "change_1y_pct": _CHANGE,
        "change_5y_pct": _CHANGE,
        "products": pa.Column(None, pa.Check.ge(1), nullable=False),
    },
    unique=["medicine"],
)
MEDICINE_MONTH = pa.DataFrameSchema(
    {
        "medicine": _TEXT,
        "name": _TEXT,
        "year": pa.Column(None, pa.Check.in_range(2013, 2100), nullable=False),
        "price_usd": _PRICE,
        "lowest_price_usd": _PRICE,
        "highest_price_usd": _PRICE,
        "change_1y_pct": _CHANGE,
    },
    unique=["medicine", "month"],
)
