"""The pipeline of nonprofits against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/nonprofits/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_nonprofits import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_nonprofits import GOLD, Ctx


def test_the_whole_list(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((n, revenue, told),) = ctx.rows(
        f"SELECT count(*), sum(revenue_usd) / 1e12, avg((field_code <> 'Z')::INT) FROM {GOLD}.dim_organization"
    )
    assert n > 1_700_000 and 3 < revenue < 10 and told > 0.6
