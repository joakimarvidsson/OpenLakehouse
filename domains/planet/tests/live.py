"""The planet pipeline against the sources themselves. Not collected by default, because it needs the internet:
``uv run pytest domains/planet/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_planet import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_planet import GOLD, Ctx


def test_all_files(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((first, years, warmer, co2),) = ctx.rows(
        "SELECT min(year), count(*), max(mean_10y_c), max(co2_ppm) FROM " + GOLD + ".fct_year"
    )
    assert first == 1850 and years >= 177 and 1.1 < warmer < 2 and 427 < co2 < 500
