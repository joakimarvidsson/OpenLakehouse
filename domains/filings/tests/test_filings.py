"""The filings pipeline on real figures of 13 companies, recorded from the SEC in
``infra/compose/fixtures/sec_filings.json``, and the rules on figures that were changed by hand."""

from __future__ import annotations

import copy
import datetime as dt
import json
import re
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_filings import pipeline as mod
from openlakehouse_filings import source
from pyiceberg.catalog.sql import SqlCatalog

RECORDED = json.loads((Path(__file__).parents[3] / "infra/compose/fixtures/sec_filings.json").read_text())
PARAMS = {"years": 2, "end_year": 2025, "details": 100, "quarters": True, "filings": True}
CONTACT = "Unit test test@example.com"
APPLE, ACCENTURE = "0000320193", "0001467373"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "filings_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges = {}, []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.execute(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


def served(data, asked):
    """The SEC, answering with the recorded figures."""

    def answer(request):
        asked.append(request)
        name = request.url.path.removesuffix(".json")
        if name.startswith("/submissions/CIK"):
            company = data["companies"].get(name.removeprefix("/submissions/CIK"))
            return httpx.Response(200, json=company) if company else httpx.Response(404)
        rows = data["frames"].get(name.removeprefix("/api/xbrl/frames/us-gaap/"))
        return httpx.Response(200, json={"data": rows}) if rows else httpx.Response(404)

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    monkeypatch.setattr(get_settings(), "sec_contact", CONTACT)
    figures, companies, filings = source.fetch_figures, source.fetch_companies, source.fetch_filings

    def go(data=RECORDED, **params):
        asked = []
        how = {"transport": served(data, asked), "wait_s": 0, "pause_s": 0}
        monkeypatch.setattr(source, "fetch_figures", lambda *a: figures(*a, **how))
        monkeypatch.setattr(source, "fetch_companies", lambda *a: companies(*a, **how))
        monkeypatch.setattr(source, "fetch_filings", lambda *a: filings(*a, **how))
        ctx = Ctx(cat, {**PARAMS, **params})
        ctx.out, ctx.asked = [s.fn(ctx) for s in mod.pipeline.steps], asked
        return ctx

    go.catalog = cat
    return go


@pytest.fixture
def data():
    return copy.deepcopy(RECORDED)


def test_figures_become_facts_with_their_company(run):
    ctx = run()
    # As Apple reported for the year that ended on 27 September 2025.
    ((*known, margin, growth, link),) = ctx.rows(
        "SELECT year_ended_on, revenue, net_income, assets, earnings_per_share, net_margin, revenue_growth, filing_url "
        f"FROM lakehouse.gld_filings.fct_company_year WHERE company_id = '{APPLE}' AND calendar_year = 2025"
    )
    assert known == [dt.date(2025, 9, 27), 416_161e6, 112_010e6, 359_241e6, 7.46]
    assert margin == pytest.approx(112_010 / 416_161) and growth == pytest.approx(416_161 / 391_035 - 1)
    assert link.startswith("https://www.sec.gov/Archives/edgar/data/320193/")
    assert ctx.rows(
        "SELECT name, ticker, exchange, industry, city, state_code, state, region, country_code, first_year, last_year "
        f"FROM lakehouse.gld_filings.dim_company WHERE company_id IN ('{APPLE}', '{ACCENTURE}') ORDER BY 1"
    ) == [
        ("Accenture plc", "ACN", "NYSE", "Services-Business Services, NEC", "DUBLIN")
        + (None, None, None, "IE", 2024, 2025),
        ("Apple Inc.", "AAPL", "Nasdaq", "Electronic Computers", "CUPERTINO", "CA", "California", "West", "US")
        + (2024, 2025),
    ]
    # Its last filing says nothing about the place, so it is from an earlier one.
    assert ctx.rows("SELECT state, country_code FROM lakehouse.gld_filings.dim_company WHERE ticker = 'JPM'") == [
        ("New York", "US")
    ]
    joined = "lakehouse.gld_filings.fct_company_year JOIN lakehouse.gld_filings.dim_company USING (company_id)"
    assert ctx.rows(f"SELECT count(*), count(revenue), count(assets) FROM {joined}") == [(26, 26, 26)]
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.edges[0] == ([mod.SOURCE], [mod.BRONZE])
    assert {r.headers["user-agent"] for r in ctx.asked} == {CONTACT}


def test_profit_and_equity_with_other_owners_count_where_only_these_are_told(run, data):  # ADR-0198
    others = {
        "NetIncomeLoss": "ProfitLoss",
        "StockholdersEquity": "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest",
    }
    known = run().rows("SELECT * FROM lakehouse.gld_filings.fct_company_year ORDER BY company_id, calendar_year")
    apple = int(APPLE)
    for frame in list(data["frames"]):
        concept, rest = frame.split("/", 1)
        if concept in others:
            rows = data["frames"][frame]
            data["frames"][frame] = [r for r in rows if r["cik"] != apple]
            # Of the other companies both are told, and their own shareholders count.
            both = [r if r["cik"] == apple else r | {"val": r["val"] + 1e9} for r in rows]
            data["frames"][f"{others[concept]}/{rest}"] = both
    again = run(data).rows("SELECT * FROM lakehouse.gld_filings.fct_company_year ORDER BY company_id, calendar_year")
    assert again == known
    # One figure of Walmart is from another filing. The link goes to its annual report.
    assert [r[-1] for r in again if r[0] == "0000104169"][1].endswith("/000010416926000055/")


QUARTER = "lakehouse.gld_filings.fct_company_quarter"


def test_what_companies_do_with_their_money(run):  # ADR-0149
    rows = run().rows(
        "SELECT ticker, round(capital_expenditure / 1e9, 1), round(free_cash_flow / 1e9, 1), "
        "round(dividends_paid / 1e9, 1), round(share_buybacks / 1e9, 1), round(cash / 1e9, 1), "
        "round(long_term_debt / 1e9, 1) FROM lakehouse.gld_filings.fct_company_year "
        "JOIN lakehouse.gld_filings.dim_company USING (company_id) "
        "WHERE calendar_year = 2025 AND ticker IN ('AAPL', 'BA', 'JPM', 'KO', 'NVDA', 'PFE') ORDER BY 1"
    )
    assert rows == [
        ("AAPL", 12.7, 98.8, 15.4, 90.7, 35.9, 90.7),
        ("BA", 2.9, -1.9, 0.3, None, 10.9, 53.8),  # it spent more than it earned
        ("JPM", None, None, 16.6, 31.6, None, None),  # a bank has other words for these
        ("KO", 2.1, 5.3, 8.8, 0.7, 10.3, 42.1),  # its debt is reported with its leases
        ("NVDA", 6.0, 96.7, 1.0, 40.1, 10.6, 8.5),  # its investments have another name
        ("PFE", 2.6, 9.1, 9.8, None, 1.1, 64.6),  # its debt is the sum of two figures
    ]


def test_quarters_join_to_their_company_and_the_last_one_is_calculated(run):  # ADR-0130
    ctx = run()
    apple = ctx.rows(
        "SELECT calendar_quarter, quarter_ended_on, revenue, net_income, earnings_per_share, is_calculated "
        f"FROM {QUARTER} WHERE company_id = '{APPLE}' AND calendar_year = 2025 ORDER BY 1"
    )
    # As Apple reported them. Its year ends in September, and no filing has that quarter by itself: the press release
    # said 102.466 billion dollars of sales and 27.466 of profit.
    assert apple[:3] == [
        (1, dt.date(2025, 3, 29), 95_359e6, 24_780e6, 1.65, False),
        (2, dt.date(2025, 6, 28), 94_036e6, 23_434e6, 1.57, False),
        (3, dt.date(2025, 9, 27), 102_466e6, 27_466e6, None, True),
    ]
    # Its year 2024 began in October 2023, and that quarter is loaded, too.
    assert ctx.rows(
        f"SELECT count(*), min(quarter_ended_on), count(revenue) FROM {QUARTER} WHERE company_id = '{APPLE}'"
    ) == [(9, dt.date(2023, 12, 30), 9)]
    joined = f"{QUARTER} JOIN lakehouse.gld_filings.dim_company USING (company_id)"
    assert ctx.rows(f"SELECT count(*) FROM {joined}") == ctx.rows(f"SELECT count(*) FROM {QUARTER}")
    # The four quarters of a calendar year make the year, for the companies whose year it is.
    assert ctx.rows(
        "SELECT count(*), count_if(abs(q.revenue - y.revenue) > 1e6) FROM lakehouse.gld_filings.fct_company_year y "
        f"JOIN (SELECT company_id, calendar_year, sum(revenue) AS revenue FROM {QUARTER} "
        "GROUP BY ALL HAVING count(revenue) = 4) q USING (company_id, calendar_year) "
        "WHERE month(y.year_ended_on) = 12"
    ) == [(14, 0)]  # seven companies, two years


def test_a_quarter_that_is_missing_is_not_guessed(run, data):  # ADR-0130
    q2 = data["frames"]["NetIncomeLoss/USD/CY2025Q2"]
    data["frames"]["NetIncomeLoss/USD/CY2025Q2"] = [r for r in q2 if r["cik"] != 320193]
    next(r for r in data["frames"]["Revenues/USD/CY2025Q1"] if r["cik"] == 1045810)["start"] = "2024-10-01"
    ctx = run(data)
    assert ctx.rows(
        f"SELECT calendar_quarter, net_income, revenue FROM {QUARTER} WHERE company_id = '{APPLE}' "
        "AND calendar_year = 2025 AND calendar_quarter IN (2, 3) ORDER BY 1"
    ) == [(2, None, 94_036e6), (3, None, 102_466e6)]
    assert ctx.rows("SELECT frame, reason FROM lakehouse.slv_filings.figure_rejects") == [("CY2025Q1", "not a quarter")]


def test_quarters_can_be_left_out(run):  # ADR-0130
    ctx = run(quarters=False)
    assert ctx.rows(f"SELECT count(*) FROM {QUARTER}") == [(0,)]
    assert ctx.rows("SELECT count(*) FROM lakehouse.gld_filings.fct_company_year") == [(26,)]
    assert not [r for r in ctx.asked if re.search(r"Q\d\.json", r.url.path)]
    run()
    assert run(quarters=False).rows(f"SELECT count(*) > 0 FROM {QUARTER}") == [(True,)]  # what is there stays


def test_the_same_years_again_change_nothing(run):
    # Added up exactly: the last digit of a sum of floating point numbers depends on the order of the rows.
    q = "SELECT count(*), sum(amount::DECIMAL(38, 2)) FROM lakehouse.slv_filings.company_figures"
    first = run()
    again = run()
    assert again.rows(q) == first.rows(q)
    # The details are known, so the SEC is asked only for the filings again.
    assert [len([r for r in c.asked if "submissions" in r.url.path]) for c in (first, again)] == [26, 13]
    one = run(years=1, details=0)
    assert one.rows(
        "SELECT calendar_year, count(*) FROM lakehouse.gld_filings.fct_company_year GROUP BY 1 ORDER BY 1"
    ) == [
        (2024, 13),
        (2025, 13),
    ]


def test_only_the_largest_companies_get_details(run):
    ctx = run(details=2)
    assert ctx.rows(
        "SELECT name, ticker FROM lakehouse.gld_filings.dim_company WHERE ticker IS NOT NULL ORDER BY 1"
    ) == [("UNITEDHEALTH GROUP INC", "UNH"), ("Walmart Inc.", "WMT")]
    assert ctx.rows("SELECT count(*) FROM lakehouse.gld_filings.dim_company") == [(13,)]


def test_a_corrected_figure_replaces_the_first_and_a_withdrawn_one_goes_away(run, data):
    run()
    frame = data["frames"]["NetIncomeLoss/USD/CY2025"]
    next(r for r in frame if r["cik"] == 320193)["val"] = 1_000_000
    data["frames"]["NetIncomeLoss/USD/CY2025"] = [r for r in frame if r["cik"] != 789019]
    assert run(data).rows(
        "SELECT company_id, net_income FROM lakehouse.gld_filings.fct_company_year WHERE calendar_year = 2025 "
        f"AND company_id IN ('{APPLE}', '0000789019') ORDER BY 1"
    ) == [(APPLE, 1e6), ("0000789019", None)]


def test_a_payment_below_zero_is_set_aside(run, data):  # ADR-0149
    data["frames"]["PaymentsForRepurchaseOfCommonStock/USD/CY2025"][0]["val"] = -5
    ctx = run(data)
    assert ctx.rows("SELECT concept, reason FROM lakehouse.slv_filings.figure_rejects") == [
        ("PaymentsForRepurchaseOfCommonStock", "below zero")
    ]


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"val": None}, "not a number"),
        ({"val": -22_395_000_000_000_000}, "more than any company has"),
        ({"start": "2025-06-29"}, "not a whole year"),
        ({"end": "soon"}, "unparseable period"),
        ({"cik": None}, "missing company"),
    ],
)
def test_bad_figures_are_set_aside(run, data, change, reason):
    next(r for r in data["frames"]["NetIncomeLoss/USD/CY2025"] if r["cik"] == 320193).update(change)
    ctx = run(data)
    assert ctx.rows("SELECT concept, frame, reason FROM lakehouse.slv_filings.figure_rejects") == [
        ("NetIncomeLoss", "CY2025", reason)
    ]
    assert ctx.rows(
        f"SELECT revenue, net_income FROM lakehouse.gld_filings.fct_company_year WHERE company_id = '{APPLE}' "
        "AND calendar_year = 2025"
    ) == [(416_161e6, None)]


def test_a_run_that_fails_leaves_gold_alone(run, data):
    gold = "SELECT count(*), sum(revenue) FROM lakehouse.gld_filings.fct_company_year"
    before = run().rows(gold)
    for name in ("Assets/USD/CY2025Q4I", "NetIncomeLoss/USD/CY2025", "Assets/USD/CY2025Q3I", "Assets/USD/CY2025Q2I"):
        for r in data["frames"][name]:
            r["val"] = "?"
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(data)
    with pytest.raises(DataQualityError, match="no figures from 2011"):
        run(years=1, end_year=2011)
    assert Ctx(run.catalog, {}).rows(gold) == before


def test_a_company_without_a_place_in_its_filings_gets_the_state_of_its_address(run, data):
    for rows in data["frames"].values():
        for r in rows:
            r["loc"] = "-"
    where = "SELECT state, country_code FROM lakehouse.gld_filings.dim_company WHERE company_id = "
    ctx = run(data)
    assert ctx.rows(f"{where}'{APPLE}'") == [("California", "US")]
    assert ctx.rows(f"{where}'{ACCENTURE}'") == [(None, None)]


EVENTS = "lakehouse.gld_filings.fct_company_event"
FILINGS = "lakehouse.gld_filings.fct_company_filing"


def test_what_happened_to_a_company(run):  # ADR-0148
    ctx = run()
    joined = (
        f"{EVENTS} e JOIN lakehouse.gld_filings.dim_event d USING (item_code) "
        "JOIN lakehouse.gld_filings.dim_company c USING (company_id)"
    )
    # The attack on UnitedHealth's payment service, as it told the SEC on February 22, 2024, and two corrections.
    assert ctx.rows(
        f"SELECT c.ticker, e.filed_on, e.is_correction, d.is_warning FROM {joined} "
        "WHERE d.event = 'Serious cybersecurity incident' ORDER BY 1, 2"
    ) == [
        ("MSFT", dt.date(2024, 1, 19), False, True),
        ("MSFT", dt.date(2024, 3, 8), True, True),
        ("UNH", dt.date(2024, 2, 22), False, True),
        ("UNH", dt.date(2024, 3, 8), True, True),
        ("UNH", dt.date(2024, 4, 24), True, True),
    ]
    assert ctx.rows(f"SELECT count(*) FROM {joined}") == ctx.rows(f"SELECT count(*) FROM {EVENTS}")
    ((link,),) = ctx.rows(
        f"SELECT filing_url FROM {EVENTS} WHERE accession = '0000731766-24-000045' AND item_code = '1.05'"
    )
    assert link.startswith("https://www.sec.gov/Archives/edgar/data/731766/000073176624000045/")
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_filings.filing_rejects") == [(0,)]


def test_every_filing_has_its_kind_and_company(run):  # ADR-0148
    ctx = run()
    kinds = dict(ctx.rows(f"SELECT kind, count(*) FROM {FILINGS} GROUP BY 1"))
    assert {"Annual report", "Quarterly report", "Event", "Holdings and trades of insiders"} <= kinds.keys()
    recorded = sum(len(c["filings"]["recent"]["form"]) for c in RECORDED["companies"].values())
    assert sum(kinds.values()) == recorded
    assert ctx.rows(
        f"SELECT max(f.filed_on), any_value(c.filings_since) <= min(f.filed_on) FROM {FILINGS} f "
        f"JOIN lakehouse.gld_filings.dim_company c USING (company_id) WHERE c.ticker = 'AAPL' AND f.form = '10-K'"
    )[0][1]


def test_only_new_filings_are_stored_again(run, data):  # ADR-0148
    count = "SELECT count(*) FROM lakehouse.brz_filings.filings_raw"
    before = run().rows(count)
    assert run().rows(count) == before
    recent = data["companies"][APPLE]["filings"]["recent"]
    new = ("0000320193-27-000001", "8-K", "2027-01-04", "2027-01-02", "5.02,6.99", "x.htm", "8-K")
    for values, value in zip(recent.values(), new, strict=True):
        values.insert(0, value)
    ctx = run(data)
    assert ctx.rows(count) == [(before[0][0] + 1,)]
    # A number that the SEC adds one day gets into the dimension by itself.
    assert ctx.rows(
        f"SELECT item_code, d.event FROM {EVENTS} JOIN lakehouse.gld_filings.dim_event d USING (item_code) "
        "WHERE accession = '0000320193-27-000001' ORDER BY 1"
    ) == [("5.02", "Directors or top managers left or came"), ("6.99", "Item 6.99")]


@pytest.mark.parametrize(
    "column, value, reason",
    [
        ("filingDate", "soon", "unreadable date"),
        ("form", "", "no form"),
        ("accessionNumber", "17", "unreadable number"),
    ],
)
def test_bad_filings_are_set_aside(run, data, column, value, reason):  # ADR-0148
    data["companies"][APPLE]["filings"]["recent"][column][0] = value
    ctx = run(data)
    assert ctx.rows("SELECT company_id, reason FROM lakehouse.slv_filings.filing_rejects") == [(APPLE, reason)]


def test_filings_can_be_left_out_and_come_later(run):  # ADR-0148
    ctx = run(filings=False)
    assert ctx.rows(f"SELECT count(*) FROM {FILINGS}") == [(0,)]
    assert ctx.rows("SELECT count(filings_since) FROM lakehouse.gld_filings.dim_company") == [(0,)]
    assert run().rows(f"SELECT count(*) > 500 FROM {FILINGS}") == [(True,)]


def test_an_unknown_list_of_filings_is_an_error(run, data):  # ADR-0148
    del data["companies"][APPLE]["filings"]["recent"]["items"]
    with pytest.raises(source.SourceError, match="another list of filings"):
        run(data)


def test_the_sec_learns_who_asks():
    assert source.headers(" Example Ltd data@example.com ") == {"User-Agent": "Example Ltd data@example.com"}
    for contact in (None, "", "Example Ltd", "data@example.com", "Example\nLtd data@example.com"):
        with pytest.raises(ValueError, match="Set OLH_SEC_CONTACT"):
            source.headers(contact)


def test_a_run_without_a_contact_is_refused_before_it_starts(monkeypatch):
    monkeypatch.setattr(get_settings(), "sec_contact", None)
    with pytest.raises(ValueError, match="Set OLH_SEC_CONTACT"):
        mod.pipeline.resolve_params({})
    monkeypatch.setattr(get_settings(), "sec_contact", CONTACT)
    assert mod.pipeline.resolve_params({}) == {
        "years": 3,
        "end_year": None,
        "details": 300,
        "quarters": True,
        "filings": True,
    }
    with pytest.raises(ValueError, match="details must be"):
        mod.pipeline.resolve_params({"details": 100_000})


def test_a_year_that_ends_in_the_next_one_has_its_assets(run):
    nike = (
        "SELECT year_ended_on, assets > 3e10 FROM lakehouse.gld_filings.fct_company_year "
        "WHERE company_id = '0000320187'"
    )
    assert run().rows(f"{nike} AND calendar_year = 2025") == [(dt.date(2026, 5, 31), True)]
    # Loading the year before again takes nothing away from 2025, although it loads two quarters of it.
    assert run(years=1, end_year=2024).rows(f"{nike} AND calendar_year = 2025") == [(dt.date(2026, 5, 31), True)]


def test_years():
    today = dt.date(2026, 12, 26)
    assert mod.wanted_years({"years": 3, "end_year": None}, today) == [2024, 2025, 2026]
    assert mod.wanted_years({"years": 20, "end_year": 2011}, today) == [2009, 2010, 2011]
    for bad in ({"years": 0, "end_year": None}, {"years": 1, "end_year": 2027}, {"years": 1, "end_year": 2008}):
        with pytest.raises(ValueError, match="must be from"):
            mod.wanted_years(bad, today)


def test_an_unknown_format_is_an_error():
    page = httpx.MockTransport(lambda r: httpx.Response(200, text="<html>maintenance</html>"))
    with pytest.raises(source.SourceError, match="does not know"):
        list(source.fetch_figures("http://x", CONTACT, source.frames([2025]), page, 0, 0))
