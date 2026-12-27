"""The health pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/health/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_health import pipeline as mod
from openlakehouse_health import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog
from test_health import GOLD, Ctx


def test_all_data_sets(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    measures = dict(ctx.rows(f"SELECT measure, counties FROM {GOLD}.dim_measure"))
    assert {"diabetes", "obesity", "smoking"} <= set(measures) and min(measures.values()) > 2_000
    new = set(measures) - {name for name, _ in sql.MEASURES.values()}
    assert not new, f"measures without a name of ours: {new}"
    ((newest, deaths),) = ctx.rows(
        f"SELECT max(month_end), arg_max(deaths, month_end) FROM {GOLD}.fct_usa_overdose_month WHERE drug = 'any'"
    )
    assert newest > dt.date.today() - dt.timedelta(days=270) and 30_000 < deaths < 150_000
    # What was published for 2023, the year with the most: 112,000 in the 12 months to June
    ((peak,),) = ctx.rows(f"SELECT max(deaths) FROM {GOLD}.fct_usa_overdose_month WHERE drug = 'any'")
    assert 110_000 < peak < 116_000
    assert ctx.rows(f"SELECT count(DISTINCT state_code) FROM {GOLD}.fct_state_death_rate") == [(51,)]
