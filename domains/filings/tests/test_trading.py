"""The trading activity pipeline (ADR-0154): files with columns as the SEC names them, and what comes out in Gold."""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_filings import trading as mod
from openlakehouse_filings import trading_source as source
from pyiceberg.catalog.sql import SqlCatalog
from test_filings import Ctx

HEADER = (
    "Date,Security,Ticker,McapRank,TurnRank,VolatilityRank,PriceRank,LitVol('000),OrderVol('000),Hidden"
    ",TradesForHidden,HiddenVol('000),TradeVolForHidden('000),Cancels,LitTrades,OddLots,TradesForOddLots,OddLotV"
    "ol('000),TradeVolForOddLots('000)"
)
ROWS = {
    (2025, 3): [
        "20250930,Stock,AAA,10,5,3,9,1000,50000,20,100,200,1000,4000,100,60,120,30,1200",
        "20250930,ETF,FFF,4,2,1,3,500,90000,0,40,0,400,9000,50,10,50,2,500",
    ],
    (2025, 4): [
        "20251001,Stock,AAA,10,5,3,9,2000,50000,20,100,400,2000,5000,100,60,120,30,2400",
        "20251002,Stock,AAA,9,5,3,9,2000,50000,20,100,400,2000,3000,100,60,120,30,2400",
        *[f"20251001,Stock,S{i},1,1,1,1,1,100,0,2,0,1,10,2,1,2,0.1,1" for i in range(40)],
    ],
}
SYMBOLS = {
    "fields": ["cik", "name", "ticker", "exchange"],
    "data": [[320193, "Triple A Inc.", "A-AA", "Nasdaq"], [2, "Now another one", "FFF", "NYSE"]],
}


def packed(rows, header=HEADER, name="q.csv") -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(name, "\n".join([header, *rows]) + "\n")
    return out.getvalue()


@pytest.fixture
def sec(monkeypatch, tmp_path):
    """A server with the files of ``files``, and what was asked."""
    files, asked = {q: packed(rows) for q, rows in ROWS.items()}, []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == "Test test@example.com"
        asked.append(request.url.path.rsplit("/", 1)[1])
        if asked[-1] == "company_tickers_exchange.json":
            asked.pop()
            return httpx.Response(200, json=SYMBOLS)
        for (year, q), body in files.items():
            if asked[-1] == f"individual_security_{year}_q{q}.zip":
                return httpx.Response(200, content=body)
        return httpx.Response(404)

    monkeypatch.setattr(get_settings(), "sec_contact", "Test test@example.com")
    monkeypatch.setattr(
        mod, "client", lambda headers: httpx.Client(transport=httpx.MockTransport(answer), headers=headers)
    )
    monkeypatch.setattr(mod, "current", lambda today=None: (2026, 1))
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def run(**params):
        ctx = Ctx(cat, mod.pipeline.resolve_params(params))
        asked.clear()
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    return files, asked, run


def test_from_the_files_to_gold(sec):
    files, asked, run = sec
    ctx = run()
    # The quarter that is not there yet is no error, and the first one that is missing further back ends it.
    assert asked == [f"individual_security_{q}.zip" for q in ("2026_q1", "2025_q4", "2025_q3", "2025_q2")]
    assert ctx.rows("SELECT * FROM lakehouse.gld_trading.dim_security WHERE ticker IN ('AAA', 'FFF') ORDER BY 1") == [
        ("AAA", "Triple A Inc.", "Stock", "Nasdaq", "0000320193", dt.date(2025, 9, 30), dt.date(2025, 10, 2), 3, 9),
        ("FFF", "Now another one", "Fund", "NYSE", "0000000002", dt.date(2025, 9, 30), dt.date(2025, 9, 30), 1, 4),
    ]
    rows = ctx.rows(
        "SELECT month_end, days, shares_traded, shares_traded_per_day, cancels_per_trade, traded_of_ordered_pct, "
        "hidden_trades_pct, hidden_shares_pct, odd_lot_trades_pct, shares_per_trade, change_1m_pct "
        "FROM lakehouse.gld_trading.fct_security_month WHERE ticker = 'AAA' ORDER BY 1"
    )
    assert [r[0] for r in rows] == [dt.date(2025, 9, 30), dt.date(2025, 10, 31)]
    assert rows[0][1:] == pytest.approx((1, 1.2e6, 1.2e6, 40, 2, 20, 20, 50, 10_000, None))
    assert rows[1][1:] == pytest.approx((2, 4.8e6, 2.4e6, 40, 4, 20, 20, 50, 20_000, 100))
    assert ctx.rows(
        "SELECT kind, securities, shares_traded FROM lakehouse.gld_trading.fct_market_day "
        "WHERE trade_date = DATE '2025-09-30' ORDER BY 1"
    ) == [("Fund", 1, 500_000), ("Stock", 1, 1_200_000)]


def test_a_symbol_that_is_no_longer_traded_gets_no_name(sec, monkeypatch):
    files, _, run = sec
    files[2025, 4] = packed([r.replace("202510", "202512") for r in ROWS[2025, 4]])
    ctx = run()
    named = ctx.rows(
        "SELECT ticker, name FROM lakehouse.gld_trading.dim_security WHERE length(ticker) = 3 AND kind <> ''"
    )
    assert ("AAA", "Triple A Inc.") in named and ("FFF", None) in named


def test_only_a_changed_file_is_loaded_again_and_replaces_its_quarter(sec):
    files, _, run = sec
    run()
    again = run()
    assert [o.rows_out for o in again.outcomes[:2]] == [0, 0]
    files[2025, 3] = packed([ROWS[2025, 3][0].replace(",100,200,", ",100,300,")])
    ctx = run()
    assert ctx.outcomes[0].rows_out == 1
    assert ctx.rows(
        "SELECT ticker, traded_shares FROM lakehouse.slv_trading.security_days WHERE quarter = '2025-Q3'"
    ) == [("AAA", 1_300_000)]
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_trading.security_days") == [(43,)]


def test_a_row_that_breaks_a_rule_is_set_aside(sec):
    files, _, run = sec
    good = ROWS[2025, 4]
    files[2025, 4] = packed([*good, good[0]])
    ctx = run(quarters=1)
    assert ctx.rows("SELECT reason, count(*) FROM lakehouse.slv_trading.rejects GROUP BY 1") == [("there twice", 1)]
    files[2025, 4] = packed([good[0], good[1].replace("2025", "2024")])
    with pytest.raises(DataQualityError, match="1 of 2 rows of 2025-Q4"):
        run(quarters=1)


def test_other_formats_are_refused():
    row = ROWS[2025, 3][0]
    with pytest.raises(SourceError, match="no column hidden"):
        source.read(packed([row], HEADER.replace(",Hidden,", ",Secret,")), "q.zip")
    with pytest.raises(SourceError, match="different units"):
        source.read(packed([row], HEADER.replace("LitVol('000)", "LitVol")), "q.zip")
    with pytest.raises(SourceError, match="not a folder with one table"):
        source.read(b"<html>", "q.zip")
    page = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(SourceError, match="another format"):
        source.names(page, "https://www.sec.gov")
    plain = source.read(packed([row], HEADER.replace("('000)", "")), "q.zip")
    assert plain["unit"].to_pylist() == ["1"]


def test_parameters(monkeypatch, sec):
    _, _, run = sec
    with pytest.raises(DataQualityError, match="no file"):
        run(end_year=2015)
    for wrong in ({"quarters": 0}, {"end_year": 2011}):
        with pytest.raises(ValueError):
            mod.check(mod.pipeline.resolve_params(wrong))
    monkeypatch.setattr(get_settings(), "sec_contact", None)
    with pytest.raises(ValueError, match="OLH_SEC_CONTACT"):
        mod.check(mod.pipeline.resolve_params({}))
