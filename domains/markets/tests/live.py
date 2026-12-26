"""The markets pipeline against the European Central Bank itself. Not collected by default, because it needs the
internet: ``uv run pytest domains/markets/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so
that a change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_markets import pipeline as mod
from openlakehouse_markets.currencies import CURRENCIES
from pyiceberg.catalog.sql import SqlCatalog
from test_rates import Ctx


def test_the_last_weeks_from_the_ecb(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"days": 60}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    ((symbols, newest, dollar),) = ctx.rows(
        "SELECT count(DISTINCT symbol), max(trade_date), avg(close) FILTER (symbol = 'EURUSD') "
        "FROM lakehouse.gld_markets.fct_daily_features JOIN lakehouse.gld_markets.dim_symbol USING (symbol)"
    )
    print(symbols, newest, dollar, ctx.checks)
    assert symbols >= len(CURRENCIES) - 2  # a country can join the euro
    assert (dt.datetime.now(dt.UTC).date() - newest).days <= 7 and 0.5 < dollar < 2
