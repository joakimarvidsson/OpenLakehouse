"""The wealth pipeline against the source itself. Not collected by default, because it needs the internet:
``uv run pytest domains/wealth/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_wealth import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_wealth import GOLD, Ctx


def test_the_newest_archive(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((quarters, first, last),) = ctx.rows(
        f"SELECT count(*), min(quarter_end)::VARCHAR, max(quarter_end)::VARCHAR FROM {GOLD}.fct_group_quarter "
        "WHERE group_name = 'Top 1%'"
    )
    assert quarters >= 149 and first == "1989-09-30" and last >= "2026-09-30"
    ((top,),) = ctx.rows(f"SELECT share_of_net_worth_pct FROM {GOLD}.fct_group WHERE group_name = 'Top 1%'")
    assert 20 < top < 45
