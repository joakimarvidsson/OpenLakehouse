"""The mortgages pipeline against the service itself. Not collected by default, because it needs the internet:
``uv run pytest domains/mortgages/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week.

It asks for the newest year only, about 420 questions."""

from __future__ import annotations

import datetime as dt

import pytest
from openlakehouse_mortgages import pipeline as mod
from openlakehouse_mortgages import source
from pyiceberg.catalog.sql import SqlCatalog
from test_mortgages import GOLD, Ctx


def test_the_newest_year(tmp_path, monkeypatch):
    all_years = source.years
    found = {}

    def newest(*args):
        found.update(all_years(*args))
        return {max(found): found[max(found)]}

    monkeypatch.setattr(source, "years", newest)
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    assert min(found) == 2018 and max(found) >= dt.date.today().year - 2
    ((loans, denied, mean),) = ctx.rows(f"SELECT loans, denied_pct, mean_loan_usd FROM {GOLD}.fct_year")
    assert 4e6 < loans < 3e7 and 10 < denied < 50 and 1e5 < mean < 1e6
    assert ctx.rows(f"SELECT count(*), max(share_pct) > 2 FROM {GOLD}.fct_lender_year") == [(100, True)]
    assert mod.ingest(ctx).rows_out == 0
    assert pytest.approx(loans, rel=0.1) == ctx.rows(f"SELECT sum(loans) FROM {GOLD}.fct_state_year")[0][0]
