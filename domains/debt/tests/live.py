"""The debt pipeline against the US Treasury itself. Not collected by default, because it needs the internet:
``uv run pytest domains/debt/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a change
of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_debt import budget, flows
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


def test_the_whole_budget_from_the_treasury(tmp_path):  # ADR-0150
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, budget.pipeline.resolve_params({}))
    for step in budget.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    total = "lakehouse.gld_budget.fct_budget_total_month"
    assert ctx.rows(f"SELECT round(balance_12m_usd / 1e9) FROM {total} WHERE month_end = '2020-09-30'") == [(-3132.0,)]
    ((months, newest),) = ctx.rows(f"SELECT count(*), max(month_end) FROM {total}")
    today = dt.datetime.now(dt.UTC).date()
    assert months > 140 and today - newest < dt.timedelta(days=80)  # a month comes out in the middle of the next one
    ((days, last),) = ctx.rows("SELECT count(*), max(record_date) FROM lakehouse.gld_budget.fct_cash_day")
    assert days > 5300 and today - last < dt.timedelta(days=10)
    unnamed = ctx.rows("SELECT line FROM lakehouse.gld_budget.dim_budget_line WHERE meaning IS NULL")
    assert unnamed == [], "new lines of the budget: add them to LINES"


def test_the_daily_money_from_the_treasury(tmp_path):  # ADR-0251
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, flows.pipeline.resolve_params({}))
    for step in flows.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((days, last),) = ctx.rows("SELECT count(*), max(day) FROM lakehouse.gld_government_cash.fct_day")
    assert days > 5300 and dt.datetime.now(dt.UTC).date() - last < dt.timedelta(days=10)
    year = "SELECT round(usd / 1e9) FROM lakehouse.gld_government_cash.fct_theme_year WHERE fiscal_year = 2026 "
    assert ctx.rows(f"{year} AND theme = 'Social Security'") == [(1471.0,)]
    ((other,),) = ctx.rows(
        "SELECT max(share_pct) FROM lakehouse.gld_government_cash.fct_theme_year WHERE theme = 'Other' "
        "AND direction = 'Withdrawals' AND fiscal_year >= 2024"
    )
    assert other < 10, "the Treasury renamed large lines: add them to flows_names.py"
