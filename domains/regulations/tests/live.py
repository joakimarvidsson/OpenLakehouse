"""The regulations pipeline against the site itself. Not collected by default, because it needs the internet:
``uv run pytest domains/regulations/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

import datetime as dt

from openlakehouse_regulations import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_regulations import GOLD, Ctx


def test_the_newest_documents_and_all_presidents(tmp_path):
    today = dt.datetime.now(dt.UTC).date()
    ctx = Ctx(
        SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"),
        first_year=(today - dt.timedelta(days=60)).year,
    )
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((newest, rules),) = ctx.rows(
        f"SELECT max(published_on), count(*) FROM {GOLD}.fct_document WHERE kind = 'rule' AND abstract IS NOT NULL"
    )
    assert newest >= today - dt.timedelta(days=7) and rules > 100
    # Presidents who are out of office, as the Federal Register counts them
    orders = dict(ctx.rows(f"SELECT president, executive_orders FROM {GOLD}.dim_president"))
    assert {k: orders[k] for k in ("George W. Bush", "Barack Obama", "Joseph R. Biden Jr.")} == {
        "George W. Bush": 291,
        "Barack Obama": 276,
        "Joseph R. Biden Jr.": 162,
    }
