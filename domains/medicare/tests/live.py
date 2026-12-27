"""The Medicare pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/medicare/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_medicare import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_medicare import GOLD, Ctx


def test_all_figures_from_the_site(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    today = dt.date.today()
    ((drugs,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_drug")
    ((year,),) = ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_drug_recent")
    assert drugs > 5_000 and year >= today.year - 1
    ((newest,),) = ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_year")
    ((counties,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_county_year WHERE year = {newest}")
    assert newest >= today.year - 3 and counties > 3_000
    ((billions, people),) = ctx.rows(
        f"SELECT f.spending_usd / 1e9, y.people / 1e6 FROM {GOLD}.fct_program_year f JOIN {GOLD}.fct_year y "
        "USING (year) WHERE f.year = 2023 AND f.program = 'Medicare Part D' AND y.age_group = 'All'"
    )
    assert 265 < billions < 285 and 68 < people < 71
