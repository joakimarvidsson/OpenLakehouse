"""The borders pipeline against the source itself. Not collected by default, because it needs the internet:
``uv run pytest domains/borders/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_borders import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_borders import GOLD, Ctx


def test_all_counts(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((ports, first, last),) = ctx.rows(
        f"SELECT count(DISTINCT port_code), min(month)::VARCHAR, max(month)::VARCHAR FROM {GOLD}.fct_port_month"
    )
    assert ports >= 118 and first == "1996-01-01" and last >= "2026-10-01"
    # The Bureau corrects old years now and then, by little.
    ((people,),) = ctx.rows(f"SELECT people FROM {GOLD}.fct_border_year WHERE year = 2024 AND country = 'Mexico'")
    assert 175_000_000 < people < 190_000_000
    assert mod.ingest(ctx).rows_out == 0
