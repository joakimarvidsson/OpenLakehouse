"""The debt pipeline against the US Treasury itself. Not collected by default, because it needs the internet:
``uv run pytest domains/debt/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a change
of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_debt import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_debt import Ctx


def test_all_of_the_debt_from_the_treasury(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((newest, total),) = ctx.rows(
        "SELECT max(record_date), arg_max(total_usd, record_date) FROM lakehouse.gld_debt.fct_debt_day"
    )
    assert dt.datetime.now(dt.UTC).date() - newest < dt.timedelta(days=10) and 30e12 < total < 100e12
    assert ctx.rows("SELECT total_usd FROM lakehouse.gld_debt.fct_debt_day WHERE record_date = '1993-04-01'") == [
        (4225873987843.44,)
    ]
    ((first, months, cost),) = ctx.rows(
        "SELECT min(month_end), count(*), arg_max(interest_12m_usd, month_end) "
        "FROM lakehouse.gld_debt.fct_interest_month"
    )
    assert first == dt.date(2010, 5, 31) and months > 195 and 0.5e12 < cost < 5e12
    ((auctions, first, last),) = ctx.rows(
        "SELECT count(*), min(auction_date), max(auction_date) FROM lakehouse.gld_debt.fct_auction"
    )
    assert auctions > 9000 and first.year == 1993
    assert dt.datetime.now(dt.UTC).date() - last < dt.timedelta(days=14)
