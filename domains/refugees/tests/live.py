"""The refugees pipeline against the service itself. Not collected by default, because it needs the internet:
``uv run pytest domains/refugees/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week."""

from __future__ import annotations

from openlakehouse_refugees import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_refugees import GOLD, Ctx


def test_all_years(tmp_path):
    ctx = Ctx(SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh"))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    assert all(ctx.checks.values()), ctx.checks
    ((first, countries, fled),) = ctx.rows(
        "SELECT min(year), count(DISTINCT country_code), sum(fled_from) FILTER (year = 2024) "
        f"FROM {GOLD}.fct_country_year"
    )
    assert first == 1951 and countries > 200 and 40_000_000 < fled < 50_000_000
    # The agency published 729,100 new applications in the USA for 2024.
    rows = ctx.rows(
        f"SELECT new_applications_here FROM {GOLD}.fct_country_year WHERE country_code = 'USA' AND year = 2024"
    )
    assert 729_000 < rows[0][0] < 730_000
