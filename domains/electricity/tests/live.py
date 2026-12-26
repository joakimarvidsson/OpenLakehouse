"""The electricity pipeline against Ember itself. Not collected by default, because it needs the internet:
``uv run pytest domains/electricity/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_electricity import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_electricity import Ctx


def test_every_country_from_ember(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((countries, monthly, year, month),) = ctx.rows(
        "SELECT count(*), count(last_month), max(last_year), max(last_month) "
        "FROM lakehouse.gld_electricity.dim_country WHERE NOT is_group"
    )
    today = dt.date.today()
    assert countries > 200 and monthly > 80
    assert year >= today.year - 2 and today - month < dt.timedelta(days=100)
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_electricity.rejects") == [(0,)]
