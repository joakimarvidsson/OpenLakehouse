"""The positions pipeline against the CFTC itself. Not collected by default, because it needs the internet:
``uv run pytest domains/positions/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

from openlakehouse_positions import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_positions import Ctx


def test_the_last_reports_from_the_cftc(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"weeks": 12}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    markets, reports, named, grouped = ctx.rows(
        "SELECT count(DISTINCT market_code), count(DISTINCT report_date), count(exchange) / count(*), "
        "count(*) FILTER (commodity_group <> 'NOT CLASSIFIED') / count(*) "
        "FROM lakehouse.gld_positions.fct_market_report JOIN lakehouse.gld_positions.dim_market USING (market_code)"
    )[0]
    assert markets > 200 and reports >= 6 and named == 1 and grouped > 0.8 and all(ctx.checks.values())
