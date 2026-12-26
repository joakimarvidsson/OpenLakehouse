"""The central banks pipeline against the BIS itself. Not collected by default, because it needs the internet:
``uv run pytest domains/centralbanks/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_centralbanks import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_centralbanks import GOLD, Ctx


def test_every_central_bank_from_the_bis(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((countries, with_rate, day, month),) = ctx.rows(
        "SELECT count(*), count(rate_country_code), max(last_rate_day), max(last_inflation_month) "
        f"FROM {GOLD}.dim_country"
    )
    today = dt.date.today()
    assert countries > 60 and with_rate > 50
    assert today - day < dt.timedelta(days=30) and today - month < dt.timedelta(days=100)
    ((houses, quarter),) = ctx.rows(
        f"SELECT count(DISTINCT country_code), max(quarter_end) FROM {GOLD}.fct_country_quarter"
    )
    assert houses > 55 and today - quarter < dt.timedelta(days=200)
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_central_banks.rejects") == [(0,)]
