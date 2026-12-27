"""Trades of insiders (ADR-0195): files with columns as the SEC describes them, and what comes out in Gold."""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import duckdb
import httpx
import pyarrow as pa
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_filings import insiders as mod
from openlakehouse_filings import insiders_source as source
from openlakehouse_filings import insiders_sql
from pyiceberg.catalog.sql import SqlCatalog
from test_filings import Ctx

GOLD = "lakehouse.gld_insiders"
PEOPLE = {"1": ("DOE JANE", "Officer,Director", "Chief Executive Officer"), "2": ("ROE RICHARD", "Director", "")}
FUNDS = {"8": ("Fund A LP", "TenPercentOwner", ""), "9": ("Fund B LP", "TenPercentOwner", "")}


def report(n, filed, *owners, form="4", company="100", name="Alpha Inc.", ticker="AAA", plan="0"):
    who = PEOPLE | FUNDS
    return (
        {
            "ACCESSION_NUMBER": n,
            "FILING_DATE": filed,
            "DOCUMENT_TYPE": form,
            "ISSUERCIK": company,
            "ISSUERNAME": name,
            "ISSUERTRADINGSYMBOL": ticker,
            "REMARKS": 'He said "yes"',
            "AFF10B5ONE": plan,
        },
        [
            {
                "ACCESSION_NUMBER": n,
                "RPTOWNERCIK": o,
                "RPTOWNERNAME": who[o][0],
                "RPTOWNER_RELATIONSHIP": who[o][1],
                "RPTOWNER_TITLE": who[o][2],
                "RPTOWNER_STREET1": "1 Secret Road",
            }
            for o in owners
        ],
    )


def trade(n, sk, day, code, shares, price, after, **more):
    row = {
        "ACCESSION_NUMBER": n,
        "NONDERIV_TRANS_SK": sk,
        "SECURITY_TITLE": "Common Stock",
        "TRANS_DATE": day,
        "TRANS_CODE": code,
        "TRANS_TIMELINESS": "",
        "TRANS_SHARES": shares,
        "TRANS_PRICEPERSHARE": price,
        "TRANS_ACQUIRED_DISP_CD": "D" if code in "SFDG" else "A",
        "SHRS_OWND_FOLWNG_TRANS": after,
        "DIRECT_INDIRECT_OWNERSHIP": "D",
    }
    return row | more


REPORTS = {
    "2026q2": (
        [
            report("a1", "04-MAY-2026", "1"),
            report("a2", "05-MAY-2026", "2", ticker="NASDAQ: AAA", plan="1"),
            report("a3", "06-MAY-2026", "9", "8"),
            report("a4", "06-MAY-2026", "9"),
        ],
        [
            trade("a1", "1", "01-MAY-2026", "P", "100", "10.0", "300"),
            trade("a1", "2", "01-MAY-2026", "A", "50", "", "350"),
            trade("a2", "3", "04-MAY-2026", "S", "40", "11", "0"),
            trade("a2", "4", "04-MAY-2026", "S", "10", "12000", "90"),  # the total in place of the price
            trade("a3", "5", "05-MAY-2026", "P", "1000", "10", "5000"),
            trade("a4", "6", "05-MAY-2026", "P", "1000", "10", "5000"),  # the same purchase, by the other fund
            *[trade("a1", str(20 + i), "02-MAY-2026", "F", "1", "10", "349") for i in range(40)],
        ],
    ),
    "2026q3": (
        [
            report("b1", "10-JUL-2026", "1", form="4/A", ticker="none"),
            report("b2", "13-JUL-2026", "2", company="200", name="Beta Corp", ticker="N/A"),
        ],
        [
            trade("b1", "7", "01-MAY-2026", "P", "120", "10", "320", TRANS_TIMELINESS="L"),
            trade("b2", "8", "10-JUL-2026", "G", "5", "0", "95", DIRECT_INDIRECT_OWNERSHIP="I"),
            *[trade("b2", str(70 + i), "10-JUL-2026", "M", "1", "2.5", "95") for i in range(40)],
        ],
    ),
}


def tsv(rows, leave_out=()):
    columns = [c for c in rows[0] if c not in leave_out]
    return "\n".join("\t".join(r) for r in [columns, *[[row[c] for c in columns] for row in rows]]) + "\n"


def packed(reports, trades, leave_out=()):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("SUBMISSION.tsv", tsv([r for r, _ in reports], leave_out))
        z.writestr("REPORTINGOWNER.tsv", tsv([o for _, owners in reports for o in owners]))
        z.writestr("NONDERIV_TRANS.tsv", tsv(trades))
    return out.getvalue()


@pytest.fixture
def sec(monkeypatch, tmp_path):
    """A server with the files of ``files``, and which of them were asked for."""
    files, asked = {q: packed(*parts) for q, parts in REPORTS.items()}, []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == "Test test@example.com" and request.url.host == "www.sec.gov"
        if request.url.path.endswith("insider-transactions-data-sets"):
            links = [f'<a href="/files/some/folder/{q}_form345.zip">{q}</a>' for q in files]
            return httpx.Response(200, text=" ".join([*links, '<a href="https://x.org/2026q4_form345.zip">x</a>']))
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
        asked.clear()
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    return files, asked, run


def test_a_trade_has_its_company_person_and_value(sec):
    _, asked, run = sec
    ctx = run()
    assert asked == ["2026q3", "2026q2"]  # not the one on another site: the contact goes to the SEC only
    assert ctx.rows(
        "SELECT trade_date, company, ticker, insider, role, title, kind, direction, shares, value_usd, change_pct, "
        f"is_planned, days_to_report FROM {GOLD}.fct_trade WHERE trade_id = 'a2-3'"
    ) == [
        (dt.date(2026, 5, 4), "Alpha Inc.", "AAA", "ROE RICHARD", "Director", None)
        + ("Sold", "Out", 40, 440, -100, True, 1)
    ]
    # A grant has no price, so no value, and a gift costs nothing.
    assert ctx.rows(f"SELECT kind, value_usd, is_direct FROM {GOLD}.fct_trade WHERE trade_id IN ('a1-2', 'b2-8')") == [
        ("Award", None, True),
        ("Gift", None, False),
    ]
    assert ctx.rows(f"SELECT name, ticker, insiders FROM {GOLD}.dim_company ORDER BY 1") == [
        ("Alpha Inc.", "AAA", 4),
        ("Beta Corp", None, 1),
    ]
    assert ctx.rows(f"SELECT name, role, title, company FROM {GOLD}.dim_insider WHERE insider_id = '0000000001'") == [
        ("DOE JANE", "Officer", "Chief Executive Officer", "Alpha Inc.")
    ]


def test_a_correction_replaces_what_it_corrects(sec):
    ctx = sec[2]()
    bought = f"SELECT trade_id, shares, is_late FROM {GOLD}.fct_trade WHERE insider = 'DOE JANE' AND code = 'P'"
    assert ctx.rows(bought) == [("b1-7", 120, True)]
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_trade WHERE trade_id = 'a1-2'") == [(1,)]  # not in the correction
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_insiders.trades WHERE code = 'P'") == [(4,)]


def test_months_count_each_purchase_once_and_no_wrong_price(sec):
    ctx = sec[2]()
    may = dt.date(2026, 5, 31)
    columns = "month_end, who, buyers, sellers, bought_usd, sold_usd, sold_by_plan_usd"
    assert ctx.rows(f"SELECT {columns}, net_usd FROM {GOLD}.fct_company_month ORDER BY who") == [
        (may, "Directors and officers", 1, 1, 1200, 440, 440, 760),
        (may, "Large owners", 1, 0, 10_000, 0, 0, 10_000),
    ]
    assert ctx.rows(f"SELECT {columns}, buyers_pct FROM {GOLD}.fct_market_month ORDER BY who LIMIT 1") == [
        (may, "Directors and officers", 1, 1, 1200, 440, 440, 50)
    ]
    assert ctx.rows(f"SELECT trade_id FROM {GOLD}.fct_trade WHERE is_price_doubtful") == [("a2-4",)]


@pytest.mark.parametrize(
    ("shares", "price", "company", "doubtful"),
    [
        ("131387", "180000", "100", True),  # the total. There is no other trade to compare it with
        ("10", "740000", "1067983", False),  # one share costs that much
        ("2501582400", "3.45", "100", True),  # shares of which many make one receipt
        ("2501582400", "0.01", "100", False),
        ("103500000", "25.99", "100", False),
    ],
)
def test_a_price_that_cannot_be_right_has_no_value(sec, shares, price, company, doubtful):
    files, _, run = sec
    files.pop("2026q3")
    row = trade("a1", "1", "01-MAY-2026", "P", shares, price, shares)
    files["2026q2"] = packed(
        [report("a1", "04-MAY-2026", "1", company=company)],
        [row, row | {"NONDERIV_TRANS_SK": "2", "TRANS_CODE": "M", "TRANS_PRICEPERSHARE": "0.02"}],
    )
    rows = run().rows(f"SELECT kind, is_price_doubtful, value_usd FROM {GOLD}.fct_trade ORDER BY 1")
    value = None if doubtful else pytest.approx(float(shares) * float(price))
    other_unit = price == "3.45"  # then nothing says what the price of an option is for either
    option = None if other_unit else pytest.approx(float(shares) * 0.02)
    assert rows == [("Bought", doubtful, value), ("Exercise", other_unit, option)]


def test_days_before_the_first_file_are_not_a_month(sec):
    files, _, run = sec
    files.pop("2026q3")
    rows = [
        trade("a1", "1", "31-MAR-2026", "P", "10", "2", "10"),
        trade("a1", "2", "01-APR-2026", "P", "10", "2", "20"),
    ]
    files["2026q2"] = packed([report("a1", "02-APR-2026", "1")], rows)
    ctx = run()
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_trade") == [(2,)]
    for table in ("fct_market_month", "fct_company_month"):
        assert ctx.rows(f"SELECT month_end, bought_usd FROM {GOLD}.{table}") == [(dt.date(2026, 4, 30), 20.0)]


def test_a_wrong_price_of_an_option_has_no_value_either(sec):
    """A real report had more than a trillion dollars for shares from an option."""
    files, _, run = sec
    files.pop("2026q3")
    rows = [
        trade("a1", "1", "01-MAY-2026", "M", "2000000", "9000000", "5"),
        trade("a1", "2", "01-MAY-2026", "M", "100000000", "9000", "5"),
    ]
    files["2026q2"] = packed([report("a1", "04-MAY-2026", "1")], rows)
    assert run().rows(f"SELECT DISTINCT is_price_doubtful, value_usd FROM {GOLD}.fct_trade") == [(True, None)]


def test_where_people_live_is_not_loaded(sec):
    ctx = sec[2]()
    for table in ("reports_raw", "owners_raw", "trades_raw"):
        assert "Secret Road" not in str(ctx.rows(f"SELECT * FROM lakehouse.brz_insiders.{table}"))


def test_a_second_run_asks_for_new_quarters_only(sec):
    files, asked, run = sec
    newest = files.pop("2026q3")
    run()
    files["2026q3"] = newest
    ctx = run()
    assert asked == ["2026q3"] and ctx.outcomes[1].message == "42 trades of 1 quarters"
    assert ctx.rows(f"SELECT count(*), count(DISTINCT trade_id) FROM {GOLD}.fct_trade") == [(87, 87)]
    ctx = run()
    assert asked == [] and ctx.outcomes[1].message == "no new files"


def test_an_old_file_does_not_say_what_was_planned(sec):
    files, _, run = sec
    files["2026q2"] = packed(*REPORTS["2026q2"], leave_out=("AFF10B5ONE",))
    ctx = run()
    assert ctx.rows(f"SELECT is_planned FROM {GOLD}.fct_trade WHERE trade_id = 'a2-3'") == [(None,)]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"TRANS_DATE": "01-JUN-2026"}, "a trade after its report"),
        ({"TRANS_DATE": ""}, "no date"),
        ({"TRANS_CODE": "?"}, "no kind"),
        ({"TRANS_ACQUIRED_DISP_CD": "D"}, "a purchase that gives shares away or a sale that brings some"),
        ({"TRANS_SHARES": "0"}, "no shares"),
        ({"ACCESSION_NUMBER": "zz"}, "no report"),
    ],
)
def test_a_row_that_breaks_a_rule_is_set_aside(sec, change, reason):
    files, _, run = sec
    reports, trades = REPORTS["2026q2"]
    files["2026q2"] = packed(reports, [trades[0] | change, *trades[1:]])
    ctx = run()
    assert ctx.rows("SELECT reason FROM lakehouse.slv_insiders.rejects") == [(reason,)]


def test_a_file_that_is_mostly_wrong_changes_nothing(sec):
    files, _, run = sec
    reports, trades = REPORTS["2026q2"]
    files["2026q2"] = packed(reports, [t | {"TRANS_DATE": "soon"} for t in trades])
    with pytest.raises(DataQualityError, match="2026q2 broke a rule"):
        run()


def test_a_file_without_a_column_is_refused(sec):
    files, _, run = sec
    files["2026q3"] = packed(*REPORTS["2026q3"], leave_out=("ISSUERCIK",))
    with pytest.raises(SourceError, match="reports of insiders: the table SUBMISSION has no column ISSUERCIK"):
        run()


def test_what_can_be_asked_for(sec):
    with pytest.raises(ValueError, match="quarters"):
        mod.pipeline.resolve_params({"quarters": 0}) and mod.check({"quarters": 0})
    with pytest.raises(ValueError, match="end_year"):
        mod.check({"quarters": 1, "end_year": 2005})
    assert set(source.TABLES) == {"SUBMISSION", "REPORTINGOWNER", "NONDERIV_TRANS"}


def test_names_do_not_depend_on_the_order_of_the_rows(sec):
    """Several reports of one day can write a name in different ways."""
    _, _, run = sec
    ctx = run()
    trades = ctx.sql("SELECT * FROM lakehouse.slv_insiders.trades").to_pylist()
    same = [r | {"filed_on": trades[0]["filed_on"], "insider": f"{r['insider']} {i}"} for i, r in enumerate(trades)]
    con = duckdb.connect()
    found = []
    for rows in (same, same[::-1]):
        con.register("fact", pa.Table.from_pylist(rows))
        found.append(con.sql(insiders_sql.INSIDER_SQL.format(trades="trades")).fetchall())
    assert sorted(found[0]) == sorted(found[1]) and len(found[0]) > 1
