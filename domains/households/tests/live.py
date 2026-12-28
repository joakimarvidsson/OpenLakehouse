"""The pipeline of how Americans live against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/households/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_households import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_households import GOLD, Ctx


def test_all_editions(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((first, last, rent),) = ctx.rows(f"SELECT min(year), max(year), max_by(rent_usd, year) FROM {GOLD}.fct_usa_year")
    assert first == 2021 and last >= dt.date.today().year - 2 and rent > 1500
    ((counties,),) = ctx.rows(f"SELECT count(DISTINCT county_code) FROM {GOLD}.fct_county_year")
    ((cities,),) = ctx.rows(f"SELECT count(DISTINCT city_code) FROM {GOLD}.fct_city_year")
    assert counties > 3100 and cities > 600
