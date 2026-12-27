"""The air pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/air/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_air import pipeline as mod
from openlakehouse_air import source
from pyiceberg.catalog.sql import SqlCatalog
from test_air import GOLD, Ctx


def test_the_last_years_and_all_stations(tmp_path):
    first = dt.date.today().year - 3
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"), first_year=first)
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((days, counties, newest),) = ctx.rows(
        f"SELECT count(*), count(DISTINCT county_code), max(day) FROM {GOLD}.fct_county_day"
    )
    assert days > 600_000 and counties > 900 and newest > dt.date.today() - dt.timedelta(days=400)
    ((stations, placed),) = ctx.rows(f"SELECT count(*), count(latitude) FROM {GOLD}.dim_station")
    assert stations > 20_000 and placed > 0.9 * stations
    found = dict(ctx.rows(f"SELECT pollutant, count(*) FROM {GOLD}.fct_station_year GROUP BY 1"))
    assert len(found) == 7 and found["ozone"] > 2_000, found


def test_our_days_are_those_that_the_source_counts():
    """The source publishes the days of each county and year too, which this pipeline does not load."""
    columns = {"days": "Days with AQI", "highest": "Max AQI", "good": "Good Days"}
    year = dt.date.today().year - 2
    source.KINDS["counted"] = source.Kind("annual_aqi_by_county_{year}", columns)
    with source.client() as http:
        theirs = source.load(http, mod.SOURCE, "counted", year).rows.to_pylist()
        ours = source.load(http, mod.SOURCE, "days", year).rows.to_pylist()
    assert sum(int(r["days"]) for r in theirs) == len(ours)
    assert max(int(r["highest"]) for r in theirs) == max(int(r["aqi"]) for r in ours)
    assert sum(int(r["good"]) for r in theirs) == sum(r["category"] == "Good" for r in ours)
