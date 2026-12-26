"""The pipeline against NOAA and the USGS themselves. Not collected by default, because it needs the internet:
``uv run pytest domains/hazards/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_hazards import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_hazards import GOLD, Ctx


def test_storms_and_earthquakes_from_the_agencies(tmp_path):
    today = dt.datetime.now(dt.UTC).date()
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"), today.year - 2)
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((storms, newest),) = ctx.rows(f"SELECT sum(storms)::BIGINT, max(month_end) FROM {GOLD}.fct_storm_month")
    assert storms > 60_000 and today - newest < dt.timedelta(days=200)
    ((quakes, last),) = ctx.rows(f"SELECT count(*), max(day) FROM {GOLD}.fct_earthquake")
    assert quakes > 10_000 and today - last < dt.timedelta(days=3)
    ((far, all_),) = ctx.rows(f"SELECT count(*) FILTER (place_code = 'OCEAN'), count(*) FROM {GOLD}.fct_earthquake")
    assert far < all_ / 3
