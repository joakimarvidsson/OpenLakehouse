"""The pipeline of new homes against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/homes/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_homes import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_homes import GOLD, Ctx


def test_all_years(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((years, first, last),) = ctx.rows(f"SELECT count(*), min(year), max(year) FROM {GOLD}.fct_usa_year")
    assert first == 1980 and years == last - first + 1 and last >= dt.date.today().year - 2
    ((counties, month),) = ctx.rows(f"SELECT count(*), max(month_end) FROM {GOLD}.fct_county_this_year")
    assert counties > 2900 and dt.date.today() - month < dt.timedelta(days=100)
