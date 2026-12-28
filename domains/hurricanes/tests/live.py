"""The hurricanes pipeline against the source itself. Not collected by default, because it needs the internet:
``uv run pytest domains/hurricanes/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_hurricanes import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_hurricanes import GOLD, Ctx


def test_all_tracks(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((storms, first, last),) = ctx.rows(f"SELECT count(*), min(season), max(season) FROM {GOLD}.fct_storm")
    assert storms >= 3_280 and first == 1851 and last >= 2026
    ((florida, major),) = ctx.rows(
        f"SELECT hurricanes, major_hurricanes FROM {GOLD}.fct_us_state WHERE state_code = 'FL'"
    )
    assert florida >= 105 and major >= 36
    assert mod.ingest(ctx).rows_out == 0
