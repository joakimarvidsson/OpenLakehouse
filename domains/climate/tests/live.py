"""The climate pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/climate/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_climate import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_climate import GOLD, Ctx


def test_every_county_since_1895(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((months, counties, first, last),) = ctx.rows(
        f"SELECT count(*), count(DISTINCT county_code), min(year), max(month) FROM {GOLD}.fct_county_month"
    )
    assert counties == 3142 and first == 1895 and months > 4_900_000
    assert last > dt.date.today() - dt.timedelta(days=75)
    ((warmest,),) = ctx.rows(f"SELECT temperature_c FROM {GOLD}.fct_usa_year WHERE year = 2024")
    assert round(warmest * 9 / 5 + 32, 1) == 55.5
