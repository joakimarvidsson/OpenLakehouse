"""The foods pipeline against the source itself. Not collected by default, because it needs the internet:
``uv run pytest domains/foods/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_foods import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_foods import GOLD, Ctx


def test_all_foods(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((foods, sources, energy, portions),) = ctx.rows(
        f"SELECT count(*), count(DISTINCT food_source), count(energy_kcal), count(portion) FROM {GOLD}.fct_food"
    )
    assert foods >= 13_000 and sources == 3 and energy >= 0.98 * foods and portions >= 0.9 * foods
    # A new release can have new mistakes in the units: nothing but spices and tea has this much manganese
    odd = ctx.rows(
        f"SELECT food, amount_per_100g FROM {GOLD}.fct_food_nutrient WHERE (nutrient = 'Copper' AND "
        "amount_per_100g > 20) OR (nutrient = 'Manganese' AND amount_per_100g > 35 AND food NOT ILIKE '%tea%' "
        "AND food NOT ILIKE 'spices%')"
    )
    assert not odd, odd
    assert mod.ingest(ctx).rows_out == 0
