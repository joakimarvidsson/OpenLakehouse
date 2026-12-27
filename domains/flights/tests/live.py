"""The flights pipeline against the sites themselves. Not collected by default, because it needs the internet:
``uv run pytest domains/flights/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_flights import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_flights import GOLD, Ctx


def test_the_newest_month_from_the_site(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"months": 1}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    names = "brz_flights.airlines_raw: the site has the names of airlines"  # a warning only: the last names stay
    assert all(passed for check, passed in ctx.checks.items() if check != names), ctx.checks
    assert ctx.rows(f"SELECT airline_code FROM {GOLD}.dim_airline WHERE airline_name = airline_code") == []
    ((month, flights, on_time),) = ctx.rows(f"SELECT month, flights, on_time_pct FROM {GOLD}.fct_month")
    assert dt.date.today() - month < dt.timedelta(days=130) and flights > 300_000 and 50 < on_time < 95
    ((airports, located),) = ctx.rows(f"SELECT count(*), count(latitude) FROM {GOLD}.dim_airport")
    assert airports > 250 and located > 0.95 * airports
