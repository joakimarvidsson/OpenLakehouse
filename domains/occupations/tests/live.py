"""The occupations pipeline against the sources themselves. Not collected by default, because it needs the internet:
``uv run pytest domains/occupations/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_occupations import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_occupations import GOLD, Ctx


def test_all_occupations(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((jobs, ai, robots, education, skills),) = ctx.rows(
        "SELECT count(*), count(ai_exposure_pct), count(robot_exposure), count(typical_education), count(top_skills) "
        f"FROM {GOLD}.fct_occupation"
    )
    assert jobs >= 1000 and min(ai, robots, education, skills) >= 0.85 * jobs, "a new scale or new codes?"
    assert mod.ingest(ctx).rows_out == 0
