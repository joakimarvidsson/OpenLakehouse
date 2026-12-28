"""Pandera data contracts of the foods tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import NUTRIENTS

_KEY = pa.Column(None, pa.Check.gt(0), nullable=False)
_NAME = pa.Column(str, nullable=False)
_ENERGY = pa.Column(None, pa.Check.in_range(0, 905), nullable=True)  # pure fat has 902 kcal in 100 g
_GRAMS = pa.Column(None, pa.Check.in_range(0, 100.5), nullable=True)

NUTRIENT = pa.DataFrameSchema(
    {"nutrient_id": _KEY, "nutrient": pa.Column(str, pa.Check.isin([n.name for n in NUTRIENTS]), nullable=False)},
    unique=["nutrient_id"],
)
GROUP = pa.DataFrameSchema({"food_group_id": _KEY, "food_group": _NAME}, unique=["food_group_id"])
FOOD = pa.DataFrameSchema(
    {
        "food_id": _KEY,
        "food": _NAME,
        "food_group_id": _KEY,
        "food_source": _NAME,
        "energy_kcal": _ENERGY,
        "protein_g": _GRAMS,
        "fat_g": _GRAMS,
        "carbohydrate_g": _GRAMS,
        "water_g": _GRAMS,
    },
    unique=["food_id"],
)
AMOUNT = pa.DataFrameSchema(
    {"food_id": _KEY, "nutrient_id": _KEY, "amount_per_100g": pa.Column(None, pa.Check.ge(0), nullable=False)},
    unique=["food_id", "nutrient_id"],
)
PORTION = pa.DataFrameSchema(
    {"food_id": _KEY, "portion_no": _KEY, "grams": pa.Column(None, pa.Check.gt(0), nullable=False)},
    unique=["food_id", "portion_no"],
)
GROUPS = pa.DataFrameSchema({"food_group_id": _KEY, "foods": _KEY, "energy_kcal": _ENERGY}, unique=["food_group_id"])
