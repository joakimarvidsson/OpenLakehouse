"""The conflicts pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/conflicts/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_conflicts import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_conflicts import GOLD, Ctx


def test_all_events(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((n, deaths, countries),) = ctx.rows(
        f"SELECT count(*), sum(deaths), count(DISTINCT country_code) FROM {GOLD}.fct_event WHERE NOT is_preliminary"
    )
    assert n > 400_000 and deaths > 4_000_000 and countries > 120
