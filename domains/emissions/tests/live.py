"""The pipeline against the file itself. Not collected by default, because it needs the internet:
``uv run pytest domains/emissions/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_emissions import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_emissions import GOLD, Ctx


def test_emissions_from_our_world_in_data(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((first, newest, gases),) = ctx.rows(
        "SELECT min(year), max(year) FILTER (co2_tonnes IS NOT NULL), max(year) FILTER (warming_celsius IS NOT NULL) "
        f"FROM {GOLD}.fct_area_year WHERE area_code = 'WORLD'"
    )
    assert first == 1750 and newest >= dt.datetime.now(dt.UTC).year - 2 and gases >= newest - 2
