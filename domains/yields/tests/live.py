"""The yields pipeline against the US Treasury and the ECB themselves. Not collected by default, because it needs the
internet:
``uv run pytest domains/yields/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a change
of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_yields import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_yields import Ctx


def test_the_newest_rates_from_the_treasury(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"from_year": 2023}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((newest, rate),) = ctx.rows(
        "SELECT max(rate_date), arg_max(rate_10y, rate_date) FROM lakehouse.gld_yields.fct_curve_day"
    )
    assert dt.datetime.now(dt.UTC).date() - newest < dt.timedelta(days=10) and 0 < rate < 20
    ((newest, aaa, all_of_them),) = ctx.rows(
        "SELECT max(rate_date) FILTER (euro_10y IS NOT NULL), arg_max(euro_10y, rate_date), "
        "arg_max(euro_all_10y, rate_date) FROM lakehouse.gld_yields.fct_curve_day"
    )
    assert dt.datetime.now(dt.UTC).date() - newest < dt.timedelta(days=10) and -5 < aaa <= all_of_them < 20
    # Two years paid more than ten on every day of 2023.
    assert ctx.rows(
        "SELECT count(*), count_if(is_inverted)::BIGINT FROM lakehouse.gld_yields.fct_curve_day "
        "WHERE year(rate_date) = 2023"
    ) == [(250, 250)]
