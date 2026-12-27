"""Private offerings (ADR-0196): files with columns as the SEC has them, and what comes out in Gold."""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_filings import offerings as mod
from openlakehouse_filings import offerings_source as source
from pyiceberg.catalog.sql import SqlCatalog
from test_filings import Ctx

GOLD = "lakehouse.gld_offerings"


def notice(n, filed, sold, offering="021-1", company="100", industry="Other Technology", offered="5000000", **more):
    """The three rows of one notice."""
    fund = industry == "Pooled Investment Fund"
    row = {
        "ACCESSIONNUMBER": n,
        "FILE_NUM": f"{offering}        ",
        "FILING_DATE": filed,
        "SUBMISSIONTYPE": "D",
        "TESTORLIVE": "LIVE",
        "IS_PRIMARYISSUER_FLAG": "YES",
        "CIK": company,
        "ENTITYNAME": f"Company {company}",
        "STREET1": "1 Secret Road",
        "ISSUERPHONENUMBER": "555-0100",
        "CITY": "AUSTIN",
        "STATEORCOUNTRY": "TX",
        "ENTITYTYPE": "Corporation",
        "YEAROFINC_VALUE_ENTERED": "2025",
        "INDUSTRYGROUPTYPE": industry,
        "INVESTMENTFUNDTYPE": "Hedge Fund" if fund else "",
        "REVENUERANGE": "Decline to Disclose",
        "FEDERALEXEMPTIONS_ITEMS_LIST": "06b, 3C, 3C.7" if fund else "06c",
        "SALE_DATE": "2026-05-01",
        "ISEQUITYTYPE": "" if fund else "true",
        "ISDEBTTYPE": "",
        "ISOPTIONTOACQUIRETYPE": "" if fund else "true",
        "ISPOOLEDINVESTMENTFUNDTYPE": "true" if fund else "",
        "ISBUSINESSCOMBINATIONTRANS": "false",
        "MINIMUMINVESTMENTACCEPTED": "0",
        "TOTALOFFERINGAMOUNT": offered,
        "TOTALAMOUNTSOLD": sold,
        "TOTALNUMBERALREADYINVESTED": "3",
        "SALESCOMM_DOLLARAMOUNT": "0",
    }
    return row | more


FUND = {"industry": "Pooled Investment Fund", "offered": "Indefinite"}
NOTICES = {
    "2026q2": [
        notice("a1", "04-MAY-2026", "1000000"),
        notice("a2", "05-MAY-2026", "250000000", "021-2", "200", **FUND),
        notice("a3", "06-MAY-2026", "250000000", "021-3", "300", **FUND),  # the same money, by a sister fund
        notice("a4", "07-MAY-2026", "900000", "021-4", "400", SUBMISSIONTYPE="D/A"),  # its first notice is older
        notice("a5", "08-MAY-2026", "700000", "021-5", "500", ISBUSINESSCOMBINATIONTRANS="true"),
        notice("a6", "08-MAY-2026", "3000000000", "021-6", "600", STATEORCOUNTRY="X0", CITY="LONDON"),
        notice("a7", "08-MAY-2026", "9000000", "021-10", "1000", SALE_DATE="2020-01-31"),  # raised over six years
        *[notice(f"z{i}", "11-MAY-2026", "0", f"021-9{i}", "900", SALE_DATE="") for i in range(40)],
    ],
    "2026q3": [
        notice("b1", "2026-07-10", "1500000", SUBMISSIONTYPE="D/A"),
        notice("b2", "13-JUL-2026", "1200000", SUBMISSIONTYPE="D/A"),  # less than before: nothing new
        notice("b3", "14-JUL-2026", "3000000", "021-6", "600", SUBMISSIONTYPE="D/A", STATEORCOUNTRY="X0"),
        notice("b4", "15-JUL-2026", "5", "021-7", "700", TESTORLIVE="TEST"),
        *[notice(f"y{i}", "15-JUL-2026", "0", f"021-8{i}", "900", SALE_DATE="") for i in range(40)],
    ],
}


def packed(rows, leave_out=()):
    out = io.BytesIO()
    tables = {
        "FORMDSUBMISSION": source.REPORT,
        "ISSUERS": (*source.ISSUER, "STREET1", "ISSUERPHONENUMBER"),
        "OFFERING": source.OFFERING,
    }
    with zipfile.ZipFile(out, "w") as z:
        for table, columns in tables.items():
            there = [c for c in columns if c not in leave_out]
            z.writestr(
                f"2026Q3_d/{table}.tsv",
                "\n".join("\t".join(r) for r in [there, *[[x[c] for c in there] for x in rows]]),
            )
        z.writestr("2026Q3_d/RELATEDPERSONS.tsv", "ACCESSIONNUMBER\tLASTNAME\na1\tSecretperson\n")
    return out.getvalue()


@pytest.fixture
def sec(monkeypatch, tmp_path):
    """A server with the files of ``files``, and which of them were asked for."""
    files, asked = {q: packed(rows) for q, rows in NOTICES.items()}, []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == "Test test@example.com" and request.url.host == "www.sec.gov"
        if request.url.path.endswith("form-d-data-sets"):
            links = [f'<a href="/files/some/folder/{q}_d{"_0" if q < "2026q3" else ""}.zip">{q}</a>' for q in files]
            return httpx.Response(200, text=" ".join([*links, '<a href="https://x.org/2026q4_d.zip">x</a>']))
        asked.append(request.url.path.rsplit("/", 1)[1][:6])
        return httpx.Response(200, content=files[asked[-1]])

    monkeypatch.setattr(get_settings(), "sec_contact", "Test test@example.com")
    monkeypatch.setattr(get_settings(), "sec_files_url", "https://www.sec.gov")
    monkeypatch.setattr(
        mod, "client", lambda headers: httpx.Client(transport=httpx.MockTransport(answer), headers=headers)
    )
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def run(**params):
        ctx = Ctx(cat, mod.pipeline.resolve_params(params))
        for step in mod.pipeline.steps:
            step.fn(ctx)
        return ctx

    return files, asked, run


def test_only_new_money_counts(sec):
    _, asked, run = sec
    ctx = run()
    assert asked == ["2026q3", "2026q2"]
    rows = ctx.rows(
        f"SELECT accession, raised_usd, is_doubtful, is_repeat FROM {GOLD}.fct_notice "
        "WHERE company_id <> '0000000900' ORDER BY accession"
    )
    assert rows == [
        ("a1", 1_000_000, False, False),
        ("a2", 250_000_000, False, False),
        ("a3", 250_000_000, False, True),
        ("a4", None, False, False),
        ("a5", 700_000, False, False),
        ("a6", None, True, False),  # the next notice has a thousandth of it
        ("a7", None, False, False),
        ("b1", 500_000, False, False),
        ("b2", 0, False, False),
        ("b3", 3_000_000, False, False),
    ]
    assert ctx.rows("SELECT reason, count(*) FROM lakehouse.slv_offerings.rejects GROUP BY 1") == [("a test", 1)]


def test_months_keep_funds_apart_and_leave_out_mergers_and_repeats(sec):
    _, _, run = sec
    ctx = run()
    assert ctx.rows(
        f"SELECT month_end, sector, who, new_offerings, notices, raised_usd, added_later_usd, notices_without_amount "
        f"FROM {GOLD}.fct_month ORDER BY 1, 2"
    ) == [
        (dt.date(2026, 5, 31), "Funds", "Funds", 2, 2, 250_000_000, 0, 0),
        (dt.date(2026, 5, 31), "Technology", "Companies", 44, 45, 1_000_000, 0, 3),
        (dt.date(2026, 7, 31), "Technology", "Companies", 40, 43, 0, 3_500_000, 0),
    ]
    # London is in no state.
    assert ctx.rows(
        f"SELECT state, region, who, sum(raised_usd) FROM {GOLD}.fct_state_month GROUP BY ALL ORDER BY 3"
    ) == [
        ("Texas", "South", "Companies", 1_000_000),
        ("Texas", "South", "Funds", 250_000_000),
    ]


def test_a_fund_that_grows_a_thousandfold_at_once_is_doubtful(sec):
    files, _, run = sec
    files.pop("2026q3")
    rows = [notice("c1", "01-APR-2026", "5000000", **FUND), notice("c2", "02-JUN-2026", "283000000000", **FUND)]
    files["2026q2"] = packed([*rows, notice("c3", "03-JUN-2026", "184000000000", "021-9", **FUND)])
    assert run().rows(f"SELECT accession, is_doubtful FROM {GOLD}.fct_notice ORDER BY 1") == [
        ("c1", False),
        ("c2", True),
        ("c3", False),
    ]


def test_an_offering_is_as_its_newest_notice_has_it(sec):
    _, _, run = sec
    ctx = run()
    assert ctx.rows(
        "SELECT first_filed_on, last_filed_on, notices, company, sold_usd, raised_usd, rule, securities, offered_usd "
        f"FROM {GOLD}.fct_offering WHERE offering_id = '021-1'"
    ) == [
        (dt.date(2026, 5, 4), dt.date(2026, 7, 13), 3, "Company 100", 1.2e6, 1.5e6, "506(c)", "Shares, Options", 5e6),
    ]
    assert ctx.rows(
        f"SELECT fund_kind, rule, securities, offered_usd FROM {GOLD}.fct_offering WHERE offering_id = '021-2'"
    ) == [("Hedge Fund", "506(b)", "Fund", None)]
    assert ctx.rows(
        f"SELECT name, city, state, country, offerings, raised_usd FROM {GOLD}.dim_issuer "
        "WHERE company_id IN ('0000000100', '0000000600') ORDER BY 1"
    ) == [
        ("Company 100", "AUSTIN", "Texas", "United States", 1, 1_500_000),
        ("Company 600", "AUSTIN", None, "United Kingdom", 1, 3_000_000),
    ]


def test_people_streets_and_telephone_numbers_are_not_stored(sec):
    _, _, run = sec
    ctx = run()
    for schema in ("brz_offerings", "slv_offerings", "gld_offerings"):
        for _, table in ctx.catalog.list_tables(schema):
            text = str(ctx.rows(f"SELECT * FROM lakehouse.{schema}.{table}"))
            assert "Secret" not in text and "555-0100" not in text


def test_a_second_run_reads_no_file_again(sec):
    _, asked, run = sec
    first = run().rows(f"SELECT * FROM {GOLD}.fct_notice ORDER BY accession")
    asked.clear()
    assert run().rows(f"SELECT * FROM {GOLD}.fct_notice ORDER BY accession") == first
    assert asked == []


def test_older_quarters_can_be_added_later(sec):
    _, asked, run = sec
    assert run(quarters=1).rows(f"SELECT raised_usd FROM {GOLD}.fct_notice WHERE accession = 'b1'") == [(None,)]
    assert run(quarters=2).rows(f"SELECT raised_usd FROM {GOLD}.fct_notice WHERE accession = 'b1'") == [(500_000,)]
    assert asked == ["2026q3", "2026q2"]


def test_a_changed_file_stops_the_run(sec):
    files, _, run = sec
    files["2026q3"] = packed(NOTICES["2026q3"], leave_out=("TOTALAMOUNTSOLD",))
    with pytest.raises(SourceError, match="no column TOTALAMOUNTSOLD"):
        run()


def test_many_bad_rows_stop_the_run(sec):
    files, _, run = sec
    files["2026q3"] = packed([notice(f"c{i}", "15-JUL-2026", "" if i < 5 else "1", f"021-{i}") for i in range(20)])
    with pytest.raises(DataQualityError, match="5 of 20 notices of 2026q3"):
        run()


@pytest.mark.parametrize("bad", [{"quarters": 0}, {"quarters": 121}, {"end_year": 2007}, {"end_year": 2999}])
def test_wrong_parameters_are_refused(monkeypatch, bad):
    monkeypatch.setattr(get_settings(), "sec_contact", "Test test@example.com")
    with pytest.raises(ValueError):
        mod.pipeline.resolve_params(bad)
