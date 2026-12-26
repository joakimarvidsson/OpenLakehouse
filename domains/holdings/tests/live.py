"""The foreign holdings pipeline against the US Treasury itself. Not collected by default, because it needs the
internet: ``uv run pytest domains/holdings/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every
week, so that a change of the format is noticed."""

from __future__ import annotations

import datetime as dt

import httpx
from openlakehouse.config import get_settings
from openlakehouse_holdings import pipeline as mod
from openlakehouse_holdings.countries import COUNTRIES, GROUPS
from pyiceberg.catalog.sql import SqlCatalog
from test_holdings import GOLD, Ctx


def test_every_country_from_the_treasury(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"), {})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((countries, newest),) = ctx.rows(f"SELECT count(*), max(last_month) FROM {GOLD}.dim_country")
    assert countries == len(COUNTRIES) + len(GROUPS) and dt.date.today() - newest < dt.timedelta(days=120)
    # The Treasury's own list of major holders has the same figures, in billions of dollars.
    answer = httpx.get(f"{get_settings().tic_url}/slt_table5.txt", follow_redirects=True, timeout=60).raise_for_status()
    ours = dict(
        ctx.rows(
            "SELECT country_name, treasuries_usd / 1e9 "
            f"FROM {GOLD}.fct_country_month JOIN {GOLD}.dim_country USING (country_code) WHERE month_end = last_month"
        )
    )
    theirs = {}
    for line in answer.text.splitlines():
        name, *values = [c.strip() for c in line.split("\t")]
        if name in ours and values:
            theirs[name] = float(values[0].replace(",", ""))
    assert len(theirs) > 15
    assert all(abs(ours[name] - value) < 0.06 for name, value in theirs.items()), theirs
