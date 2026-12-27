"""The contracts pipeline against USAspending.gov itself. Not collected by default, because it needs the internet:
``uv run pytest domains/contracts/tests/live.py``. ``.github/workflows/live-data.yml`` runs it every week, so that a
change of the format is noticed."""

from __future__ import annotations

import datetime as dt

from openlakehouse_contracts import grants
from openlakehouse_contracts import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_contracts import GOLD, Ctx


def newest_whole_year(ctx: Ctx) -> int:
    """The newest fiscal year that is over and that every large agency has published. The pipeline says when one is
    missing, as the health department was in the grants of 2026 three months after its end (ADR-0167): a warning, not a
    mistake. Every other check has to pass."""
    failed = [check for check, passed in ctx.checks.items() if not passed]
    assert all(check.endswith("has all large agencies") for check in failed), failed
    unfinished = {int(check.split()[0]) for check in failed}
    over = mod.fiscal_year(dt.datetime.now(dt.UTC).date()) - 1
    return next(year for year in range(over, over - 2, -1) if year not in unfinished)


def test_the_newest_years_from_the_site(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, mod.pipeline.resolve_params({"years": 3}))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    last = newest_whole_year(ctx)
    ((total, agencies),) = ctx.rows(
        f"SELECT sum(amount_usd) / 1e9, count(*) FROM {GOLD}.fct_agency_year WHERE fiscal_year = {last}"
    )
    assert 400 < total < 2000 and agencies > 40
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_place WHERE kind = 'state'") == [(51,)]
    ((top,),) = ctx.rows(
        f"SELECT company FROM {GOLD}.fct_company_year JOIN {GOLD}.dim_company USING (uei) "
        f"WHERE fiscal_year = {last} GROUP BY 1 ORDER BY sum(amount_usd) DESC LIMIT 1"
    )
    assert top == "LOCKHEED MARTIN"


def test_the_newest_grants_from_the_site(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, grants.pipeline.resolve_params({"years": 3}))
    for step in grants.pipeline.steps:
        step.fn(ctx)
    last = newest_whole_year(ctx)
    ((total, medicaid),) = ctx.rows(
        "SELECT sum(amount_usd) / 1e9, sum(medicaid_usd) / sum(amount_usd) FROM lakehouse.gld_grants.fct_place_year "
        f"WHERE fiscal_year = {last}"
    )
    assert 700 < total < 3000 and 0.3 < medicaid < 0.8
