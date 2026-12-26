"""The house prices pipeline against the FHFA itself. Not collected by default, because it needs the internet:
``uv run pytest domains/housing/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import csv
import datetime as dt

import httpx
from openlakehouse_housing import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_housing import GOLD, Ctx

STATES = "https://www.fhfa.gov/hpi/download/quarterly_datasets/hpi_at_state.csv"


def test_every_state_and_city_from_the_fhfa(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    kinds = dict(ctx.rows(f"SELECT kind, count(*) FROM {GOLD}.dim_place GROUP BY 1"))
    assert kinds["country"] == 1 and kinds["division"] == 9 and kinds["state"] == 51 and kinds["metro"] > 380
    ((newest,),) = ctx.rows(f"SELECT max(quarter_end) FROM {GOLD}.fct_place_quarter")
    assert dt.date.today() - newest < dt.timedelta(days=160)
    # The agency's own file for the states has the same figures.
    answer = httpx.get(STATES, follow_redirects=True, timeout=60).raise_for_status()
    theirs = {(s, int(y), int(q)): float(v) for s, y, q, v in csv.reader(answer.text.splitlines())}
    ours = {
        (s, d.year, d.month // 3): v
        for s, d, v in ctx.rows(
            "SELECT o.place_code, o.period_end, o.index_value FROM lakehouse.slv_house_prices.observations o "
            f"JOIN {GOLD}.dim_place d USING (place_code) "
            "WHERE d.kind = 'state' AND o.measure = 'all' AND o.frequency = 'quarterly'"
        )
    }
    assert ours == theirs
