"""The complaints pipeline against the CFPB itself. Not collected by default, because it needs the internet:
``uv run pytest domains/complaints/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_complaints import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_complaints import GOLD, Ctx


def test_the_newest_quarters_from_the_cfpb(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"years": 1}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((quarters, total, newest),) = ctx.rows(
        f"SELECT count(DISTINCT quarter_end), sum(complaints), max(quarter_end) FROM {GOLD}.fct_product_quarter"
    )
    assert quarters == 4 and total > 500_000 and dt.date.today() - newest < dt.timedelta(days=130)
    assert ctx.rows(f"SELECT count(*) > 2000 FROM {GOLD}.dim_company") == [(True,)]
