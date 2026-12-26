"""The agriculture pipeline against the USDA itself. Not collected by default, because it needs the internet:
``uv run pytest domains/agriculture/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

from openlakehouse_agriculture import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_agriculture import Ctx


def test_the_newest_edition_from_the_usda(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"from_year": 2020}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    # This includes the check that every country has a region: a new one needs an entry in countries.py.
    assert all(ctx.checks.values()), ctx.checks
    ((wheat, countries),) = ctx.rows(
        "SELECT sum(production_t) / 1e6, count(DISTINCT country_code) "
        "FROM lakehouse.gld_agriculture.fct_product_country_year WHERE product_code = '0410000' AND market_year = 2024"
    )
    assert 780 < wheat < 820 and countries > 100  # the world harvested about 800 million tonnes
