"""The pipeline against the OFR itself. Not collected by default, because it needs the internet:
``uv run pytest domains/funding/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_funding import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_funding import GOLD, Ctx


def test_every_series_from_the_ofr(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((repo, days),) = ctx.rows(f"SELECT max(day), count(DISTINCT day) FROM {GOLD}.fct_repo_day")
    ((quarter, funds),) = ctx.rows(
        f"SELECT max(quarter_end), arg_max(funds, quarter_end) FROM {GOLD}.fct_strategy_quarter "
        "WHERE strategy_key = 'all'"
    )
    assert dt.date.today() - repo < dt.timedelta(days=14) and days > 2900
    assert dt.date.today() - quarter < dt.timedelta(days=270) and funds > 1500


def test_the_stress_index(tmp_path):
    from openlakehouse_funding import market_stress

    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in market_stress.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((newest, days),) = ctx.rows(f"SELECT max(day), count(*) FROM {GOLD}.fct_market_stress_day")
    assert dt.date.today() - newest < dt.timedelta(days=14) and days > 6700
