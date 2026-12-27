"""The roads pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/roads/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_roads import pipeline as mod
from openlakehouse_roads import source
from pyiceberg.catalog.sql import SqlCatalog
from test_roads import GOLD, Ctx


def test_the_last_years_and_all_recalls(tmp_path):
    first = dt.date.today().year - 5
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"), first_year=first)
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    years = ctx.rows(f"SELECT year, deaths, drunk_driver_pct, dark_pct FROM {GOLD}.fct_year")
    assert len(years) >= 3 and all(r[1] > 30_000 and 20 < r[2] < 45 and 40 < r[3] < 60 for r in years), years
    ((recalls, newest),) = ctx.rows(f"SELECT count(*), max(reported_on) FROM {GOLD}.fct_recall")
    assert recalls > 30_000 and newest > dt.date.today() - dt.timedelta(days=30)


def test_the_years_with_older_codes_match_what_was_published():
    published = {1975: (44_525, 7_516), 1982: (43_945, 7_331), 2006: (42_708, 4_795)}
    with source.client() as http:
        for year, (deaths, pedestrians) in published.items():
            rows = source.crashes(http, "https://static.nhtsa.gov", year).tables["deaths"].to_pylist()
            assert len(rows) == deaths
            assert sum(int(r["per_typ"]) == (3 if year < 1982 else 5) for r in rows) == pedestrians
