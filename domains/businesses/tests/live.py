"""The business pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/businesses/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_businesses import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_businesses import GOLD, Ctx


def test_the_last_years(tmp_path):
    first = dt.date.today().year - 4
    catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(catalog, first_year=first)
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((counties, jobs),) = ctx.rows(
        f"SELECT count(DISTINCT county_code), sum(employees) FROM {GOLD}.fct_county_year WHERE year = {first}"
    )
    assert counties > 3100 and jobs > 120_000_000
