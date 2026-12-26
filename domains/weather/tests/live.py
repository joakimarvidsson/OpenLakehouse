"""The weather pipeline against NOAA itself. Not collected by default, because it needs the internet and NOAA being up:
``uv run pytest domains/weather/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that
a change of their format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_weather import pipeline as mod
from openlakehouse_weather.places import CITIES
from pyiceberg.catalog.sql import SqlCatalog
from test_weather import Ctx


def test_the_last_weeks_from_noaa(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {"days": 45, "start_date": None, "end_date": None, "stations": ""})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    (row,) = ctx.sql(
        "SELECT count(DISTINCT city) AS cities, count(DISTINCT state) AS states, max(observed_on) AS newest, "
        "avg(tmean_c) AS mean FROM lakehouse.gld_weather.fct_daily_weather "
        "JOIN lakehouse.gld_weather.dim_location USING (location_id)"
    ).to_pylist()
    print(row, ctx.checks)
    assert row["cities"] >= len(CITIES) - 5 and row["states"] >= 45  # a station can be out of service
    assert (dt.datetime.now(dt.UTC).date() - row["newest"]).days <= 30 and -30 < row["mean"] < 40
