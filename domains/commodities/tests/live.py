"""The commodities pipeline against the World Bank itself. Not collected by default, because it needs the internet:
``uv run pytest domains/commodities/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

from openlakehouse_commodities import pipeline as mod
from openlakehouse_commodities.series import SERIES
from pyiceberg.catalog.sql import SqlCatalog
from test_commodities import Ctx


def test_the_newest_edition_from_the_world_bank(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    # A series that is new, renamed or without a description needs a line in series.py.
    assert ctx.rows("SELECT commodity FROM lakehouse.gld_commodities.dim_commodity WHERE description IS NULL") == []
    ((n, prices),) = ctx.rows("SELECT count(*), sum(months) FROM lakehouse.gld_commodities.dim_commodity")
    assert n >= len(SERIES) and prices > 50_000 and all(ctx.checks.values()), ctx.checks
