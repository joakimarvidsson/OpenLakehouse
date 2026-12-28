"""The population pipeline against the sources themselves. Not collected by default, because it needs the internet:
``uv run pytest domains/population/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_population import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_population import GOLD, Ctx


def test_all_files(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    assert all(ctx.warnings.values()), ctx.warnings
    ((countries, people, peak),) = ctx.rows(
        f"SELECT count(*) FILTER (kind = 'country'), max(population_now), max(peak_year) FILTER (kind = 'world') "
        f"FROM {GOLD}.fct_area"
    )
    assert countries >= 230 and 8.2e9 < people < 10e9 and 2060 < peak <= 2100
