"""The Europe pipeline against Eurostat itself. Not collected by default, because it needs the internet:
``uv run pytest domains/europe/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a change
of the format is noticed, or a new member of the euro area."""

from __future__ import annotations

import datetime as dt

from openlakehouse_europe import pipeline as mod
from openlakehouse_europe.places import PLACES
from pyiceberg.catalog.sql import SqlCatalog
from test_europe import Ctx


def test_all_months_from_eurostat(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, {})
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    for name, first, last, countries in ctx.rows(
        "SELECT indicator, first_month, last_month, countries FROM lakehouse.gld_europe.dim_indicator"
    ):
        assert first <= dt.date(1997, 1, 1) and dt.date.today() - last < dt.timedelta(days=130), name
        assert countries >= 28, name
    members = sum(p.euro_since is not None for p in PLACES)
    assert not any(f"EA{members}," in m or m.endswith(f"EA{members}") for m in ctx.logs)  # it is the one that is used
