"""The pipeline against the OECD itself. Not collected by default, because it needs the internet:
``uv run pytest domains/economies/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_economies import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_economies import GOLD, Ctx


def test_every_indicator_from_the_oecd(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    today = dt.date.today()
    ((months, newest),) = ctx.rows(f"SELECT count(DISTINCT month_end), max(month_end) FROM {GOLD}.fct_economy_month")
    assert months > 300 and today - newest < dt.timedelta(days=100)
    ((countries,),) = ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_newest JOIN {GOLD}.dim_economy USING (economy_code) "
        f"WHERE kind = 'country' AND indicator = 'Inflation' AND period_end > DATE '{today - dt.timedelta(days=150)}'"
    )
    assert countries >= 40
    ((last,),) = ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_outlook_year WHERE is_forecast")
    assert last > today.year
