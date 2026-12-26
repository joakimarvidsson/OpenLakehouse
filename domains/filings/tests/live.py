"""The filings pipeline against the SEC itself. Not collected by default, because it needs the internet and a contact
for the SEC: ``OLH_SEC_CONTACT="Name mail@example.com" uv run pytest domains/filings/tests/live.py``.
``.github/workflows/live-data.yml`` runs it every week where the repository secret ``SEC_CONTACT`` is set."""

from __future__ import annotations

import datetime as dt

from openlakehouse_filings import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog
from test_filings import Ctx


def test_last_year_from_the_sec(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    params = {"years": 1, "end_year": dt.date.today().year - 2, "details": 5}
    ctx = Ctx(cat, mod.pipeline.resolve_params(params))
    for step in mod.pipeline.steps:
        step.fn(ctx)
    ((companies, states, revenue, tickers),) = ctx.rows(
        "SELECT count(*), count(DISTINCT state), max(revenue), count(ticker) "
        "FROM lakehouse.gld_filings.fct_company_year JOIN lakehouse.gld_filings.dim_company USING (company_id)"
    )
    print(companies, states, revenue, tickers, ctx.checks)
    assert companies > 4000 and states >= 50 and 5e11 < revenue < 2e12 and tickers >= 3
    ((invested, dividends, buybacks, debts),) = ctx.rows(
        "SELECT count(capital_expenditure), count(dividends_paid), count(share_buybacks), count(long_term_debt) "
        "FROM lakehouse.gld_filings.fct_company_year"
    )
    assert invested > 3000 and dividends > 1500 and buybacks > 1500 and debts > 1500  # ADR-0149
    ((events, companies, newest),) = ctx.rows(
        "SELECT count(*), count(DISTINCT company_id), max(filed_on) FROM lakehouse.gld_filings.fct_company_event"
    )
    assert events > 200 and companies == 5 and dt.date.today() - newest < dt.timedelta(days=100)
