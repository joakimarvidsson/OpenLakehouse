"""The pipeline against the three agencies themselves. Not collected by default, because it needs the internet:
``uv run pytest domains/counties/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_counties import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_counties import GOLD, Ctx


def test_us_counties_from_the_agencies(tmp_path):
    this_year = dt.datetime.now(dt.UTC).year
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((first, people, income, prices),) = ctx.rows(
        "SELECT min(year), max(year) FILTER (population IS NOT NULL), max(year) FILTER (income_usd IS NOT NULL), "
        f"max(year) FILTER (house_price_index IS NOT NULL) FROM {GOLD}.fct_county_year"
    )
    assert first == 1969 and min(people, income, prices) >= this_year - 2
    ((aside,),) = ctx.rows("SELECT count(*) FROM lakehouse.slv_us_counties.rejects")
    assert aside < 100
