"""The US banks pipeline against the FDIC itself. Not collected by default, because it needs the internet:
``uv run pytest domains/banks/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a change
of the format is noticed."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse_banks import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_banks import GOLD, SVB, Ctx


def test_every_bank_of_the_fdic(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {"from_year": 2021})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((banks, active, placed),) = ctx.rows(
        f"SELECT count(*), count(*) FILTER (is_active), count(latitude) FROM {GOLD}.dim_bank"
    )
    assert banks > 27_000 and 3_000 < active < 5_000 and placed > 0.85 * banks
    ((last, failures),) = ctx.rows(
        f"SELECT (SELECT max(quarter_end) FROM {GOLD}.fct_bank_quarter), (SELECT count(*) FROM {GOLD}.fct_bank_failure)"
    )
    assert dt.date.today() - last < dt.timedelta(days=170) and failures > 4_100
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_bank_failure WHERE bank_id = {SVB}") == [(1,)]
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_us_banks.rejects") == [(0,)]
    # The FDIC also adds up all banks of each state and year itself, without the branches of foreign banks.
    ((n, assets),) = ctx.rows(
        f"SELECT count(*), sum(q.assets_usd) FROM {GOLD}.fct_bank_quarter q JOIN {GOLD}.dim_bank b USING (bank_id) "
        "WHERE q.quarter_end = DATE '2022-12-31' AND b.bank_class IS DISTINCT FROM 'Insured branch of a foreign bank'"
    )
    states = {s for (s,) in ctx.rows(f"SELECT state_code FROM {GOLD}.dim_state")}
    params = {"filters": "YEAR:2022", "fields": "STALP,BANKS,ASSET,CB_SI", "limit": "200"}
    answer = httpx.get(f"{get_settings().fdic_url}/summary", params=params).json()
    theirs = [r["data"] for r in answer["data"] if r["data"].get("STALP") in states]
    assert n == pytest.approx(sum(r.get("BANKS") or 0 for r in theirs), rel=0.005)
    assert assets == pytest.approx(1000 * sum(r["ASSET"] for r in theirs), rel=0.005)
