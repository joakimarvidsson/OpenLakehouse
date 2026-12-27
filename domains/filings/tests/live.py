"""The filings pipeline against the SEC itself. Not collected by default, because it needs the internet and a contact
for the SEC: ``OLH_SEC_CONTACT="Name mail@example.com" uv run pytest domains/filings/tests/live.py``.
``.github/workflows/live-data.yml`` runs it every week where the repository secret ``SEC_CONTACT`` is set."""

from __future__ import annotations

import datetime as dt

from openlakehouse.config import get_settings
from openlakehouse.pipelines.download import client
from openlakehouse_filings import holders, insiders, insiders_source, source, trading, trading_source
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


def test_newest_quarter_of_trading_activity(tmp_path):
    """ADR-0154. The file has far more rows than the other sources, so one quarter only."""
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, trading.pipeline.resolve_params({"quarters": 1}))
    for step in trading.pipeline.steps:
        print(step.name, step.fn(ctx))
    print(ctx.checks)
    for table in ("brz_trading.activity_raw", "gld_trading.fct_security_month"):
        print(*ctx.rows(f"SELECT * FROM lakehouse.{table} WHERE ticker IN ('NVDA', 'SPY', 'BRK.B') LIMIT 9"), sep="\n")
    ((stocks, funds, newest),) = ctx.rows(
        "SELECT count(*) FILTER (kind = 'Stock'), count(*) FILTER (kind = 'Fund'), max(last_day) "
        "FROM lakehouse.gld_trading.dim_security"
    )
    assert stocks > 2500 and funds > 1000 and dt.date.today() - newest < dt.timedelta(days=200)
    ((shares, hidden),) = ctx.rows(
        "SELECT min(shares_traded_per_day), max(hidden_trades_pct) FROM lakehouse.gld_trading.fct_security_month "
        "WHERE ticker = 'NVDA'"
    )
    assert 1e7 < shares < 1e9 and 0 < hidden < 80
    # Visible and hidden trades are all trades, and nearly all are at exchanges that tell small ones.
    ((together, told),) = ctx.rows(
        "SELECT sum(trades), sum(trades_where_odd_lots_known) FROM lakehouse.slv_trading.security_days "
        "WHERE trades_where_odd_lots_known > 0"
    )
    print("all trades", together, "where small ones are told", told)
    assert 0.8 < told / together < 1.05
    s = get_settings()
    with client(headers=source.headers(s.sec_contact)) as http:
        old = trading_source.fetch(http, s.sec_files_url, (2013, 1))  # The oldest files have the same columns.
        assert old is not None and old.rows.num_rows > 200_000


def test_newest_quarter_of_fund_holdings(tmp_path):
    """ADR-0155. A quarter has about three million holdings, so one quarter only."""
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, holders.pipeline.resolve_params({"quarters": 1}))
    for step in holders.pipeline.steps:
        print(step.name, step.fn(ctx))
    print(ctx.checks)
    gold = "lakehouse.gld_holders"
    print(*ctx.rows("SELECT reason, count(*) FROM lakehouse.slv_holders.rejects GROUP BY 1"), sep="\n")
    print(*ctx.rows(f"SELECT country, count(*) FROM {gold}.dim_manager GROUP BY 1 ORDER BY 2 DESC LIMIT 20"), sep="\n")
    largest = ctx.rows(
        f"SELECT name, city, state, country, value_usd, positions FROM {gold}.fct_manager_quarter "
        f"JOIN {gold}.dim_manager USING (manager_id) WHERE size_rank <= 25 ORDER BY size_rank"
    )
    held = ctx.rows(
        f"SELECT issuer, class, holders, value_usd FROM {gold}.fct_security_quarter "
        f"JOIN {gold}.dim_security USING (security_id) ORDER BY value_usd DESC LIMIT 25"
    )
    print(*largest, *held, sep="\n")
    # Berkshire Hathaway reports about 40 companies, and nobody has more than about 7 trillion dollars.
    ((value, positions, state),) = ctx.rows(
        f"SELECT value_usd, positions, state FROM {gold}.fct_manager_quarter JOIN {gold}.dim_manager "
        "USING (manager_id) WHERE manager_id = '0001067983'"
    )
    assert 1e11 < value < 1e12 and 20 < positions < 100 and state == "Nebraska"
    assert 3e12 < largest[0][4] < 1e13 and "United States" in {r[3] for r in largest}
    ((managers, places),) = ctx.rows(f"SELECT count(*), count(DISTINCT state_code) FROM {gold}.dim_manager")
    assert managers > 6000 and places >= 50


def test_newest_quarters_of_insider_trades(tmp_path):
    """ADR-0195."""
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    ctx = Ctx(cat, insiders.pipeline.resolve_params({"quarters": 2}))
    for step in insiders.pipeline.steps:
        print(step.name, step.fn(ctx))
    print(ctx.checks)
    gold = "lakehouse.gld_insiders"
    print(*ctx.rows("SELECT reason, count(*) FROM lakehouse.slv_insiders.rejects GROUP BY 1"), sep="\n")
    print(*ctx.rows(f"SELECT * FROM {gold}.fct_market_month ORDER BY month_end DESC, who LIMIT 14"), sep="\n")
    print(*ctx.rows(f"SELECT role, count(*) FROM {gold}.fct_trade GROUP BY 1"), sep="\n")
    print(*ctx.rows(f"SELECT kind, direction, count(*) FROM {gold}.fct_trade GROUP BY 1, 2 ORDER BY 3 DESC"), sep="\n")
    print(*ctx.rows(f"SELECT is_planned, count(*) FROM {gold}.fct_trade GROUP BY 1"), sep="\n")
    columns = "trade_date, company, insider, role, kind, shares, price_usd, value_usd, is_repeat"
    largest = f"SELECT {columns} FROM {gold}.fct_trade WHERE code IN ('P', 'S') ORDER BY value_usd DESC NULLS LAST"
    print(*ctx.rows(f"{largest} LIMIT 25"), sep="\n")
    doubtful = f"SELECT {columns} FROM {gold}.fct_trade WHERE is_price_doubtful"
    print(
        *ctx.rows(f"{doubtful} ORDER BY shares * price_usd DESC LIMIT 25"),
        *ctx.rows(f"SELECT count(*) FROM ({doubtful})"),
        sep="\n",
    )
    repeats = f"SELECT {columns}, shares_after FROM {gold}.fct_trade WHERE is_repeat"
    print(*ctx.rows(f"{repeats} ORDER BY company, trade_date LIMIT 25"), sep="\n")
    print(*ctx.rows(f"SELECT count(*) FROM ({repeats})"))
    ((companies, tickers, people, trades, newest),) = ctx.rows(
        f"SELECT count(DISTINCT company_id), count(DISTINCT ticker), count(DISTINCT insider_id), count(*), "
        f"max(trade_date) FROM {gold}.fct_trade"
    )
    print(companies, tickers, people, trades, newest)
    assert companies > 3000 and tickers > 2800 and people > 10_000 and trades > 50_000
    assert dt.date.today() - newest < dt.timedelta(days=200)
    ((bought, sold),) = ctx.rows(
        f"SELECT max(bought_usd), max(sold_usd) FROM {gold}.fct_market_month WHERE who = 'Directors and officers'"
    )
    assert 1e7 < bought < 1e10 and 1e9 < sold < 1e11
    s = get_settings()
    with client(headers=source.headers(s.sec_contact)) as http:
        oldest = insiders_source.listed(http, s.sec_files_url)[-1]  # The oldest file has the same columns.
        insiders_source.download(http, oldest, tmp_path / "old.zip")
    for table in insiders_source.TABLES:
        rows = sum(t.num_rows for t in insiders_source.read(tmp_path / "old.zip", table))
        print(oldest.name, table, rows)
        assert rows > 10_000
