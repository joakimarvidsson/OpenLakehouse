"""The space pipeline against the catalogue itself. Not collected by default, because it needs the internet:
``uv run pytest domains/space/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_space import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_space import GOLD, Ctx


def test_all_files(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    assert all(ctx.warnings.values()), ctx.warnings
    ((launches, sites),) = ctx.rows(f"SELECT count(*), count(DISTINCT launch_site) FROM {GOLD}.fct_launch")
    ((working, flying),) = ctx.rows(
        f"SELECT count(*) FILTER (is_active), count(*) FILTER (is_in_orbit) FROM {GOLD}.fct_object"
    )
    assert launches > 7400 and sites > 40 and working > 15_000 and flying > 30_000
