"""The football pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/football/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_football import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_football import GOLD, Ctx


def test_all_matches(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((n, ranked),) = ctx.rows(
        f"SELECT (SELECT count(*) FROM {GOLD}.fct_match), (SELECT count(place) FROM {GOLD}.dim_team)"
    )
    assert n >= 50_000 and 190 < ranked < 230
    ((right, first, forecast, usual),) = ctx.rows(
        "SELECT avg(forecast_right_pct), avg(first_team_right_pct), avg(forecast_log_loss), avg(usual_log_loss) "
        f"FROM {GOLD}.fct_year WHERE year BETWEEN 2010 AND 2025"
    )
    assert right > first + 8 and forecast < usual - 0.12
