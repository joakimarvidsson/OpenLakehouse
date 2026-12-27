"""The fund holdings pipeline (ADR-0155): files with tables as the SEC names them, and what comes out in Gold."""

from __future__ import annotations

import datetime as dt
import io
import zipfile

import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.download import SourceError
from openlakehouse_filings import holders as mod
from openlakehouse_filings import holders_source as source
from pyiceberg.catalog.sql import SqlCatalog
from test_filings import Ctx

Q2, Q3 = dt.date(2025, 6, 30), dt.date(2025, 9, 30)
SUMMER, AUTUMN = "01jun2025-31aug2025", "01sep2025-30nov2025"
AAA, BBB, CCC = "00000AAA1", "00000BBB2", "00000CCC3"
PRICE = {AAA: 100, BBB: 20, CCC: 5}


def report(n, period, holdings, *, filed, kind="13F-HR", place="NY", amendment=None, scale=1, manager=None):
    """One report: its rows in the three tables. ``holdings`` has the number of shares of each security."""
    accession = f"{n:010d}-25-{period:%m}{n % 10000:04d}"
    day, end = f"{filed:%d-%b-%Y}".upper(), f"{period:%d-%b-%Y}".upper()
    cik = manager or n
    changed = ("Y", "1", amendment) if amendment else ("N", "", "")
    rows = []
    for i, (key, shares) in enumerate(holdings.items()):
        cusip, option = key if isinstance(key, tuple) else (key, "")
        value = round(shares * PRICE.get(cusip, 1) * scale)
        rows.append((accession, i, f'"{cusip[5:8]}" INC', "COM", cusip, "", value, shares, "SH", option))
    cover = (accession, *changed, f"FUND {cik}", "NEW YORK", place, "13F HOLDINGS REPORT")
    return (accession, day, kind, cik, end), cover, rows


def packed(reports) -> bytes:
    out = io.BytesIO()
    tables = {
        "SUBMISSION": (source.REPORT, [r[0] for r in reports]),
        "COVERPAGE": (source.COVER, [r[1] for r in reports]),
        "INFOTABLE": (source.HOLDING, [row for r in reports for row in r[2]]),
    }
    with zipfile.ZipFile(out, "w") as z:
        for name, (columns, rows) in tables.items():
            lines = ["\t".join([*columns, "MORE"]), *["\t".join([*map(str, r), "x"]) for r in rows]]
            z.writestr(f"{name}.tsv", "\n".join(lines) + "\n")
    return out.getvalue()


def quarter(period, filed, factor=1):
    """Six investors with the same three shares. The sixth one is in Canada and writes thousands of dollars."""
    return [
        report(
            n,
            period,
            {AAA: 1000 * n * factor, BBB: 100, CCC: 200},
            filed=filed,
            place="A6" if n == 6 else "NY",
            scale=0.001 if n == 6 else 1,
        )
        for n in range(1, 7)
    ]


@pytest.fixture
def sec(monkeypatch, tmp_path):
    files = {
        SUMMER: quarter(Q2, dt.date(2025, 8, 14)),
        AUTUMN: quarter(Q3, dt.date(2025, 11, 14)),
    }
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        assert request.headers["User-Agent"] == "Test test@example.com" and request.url.host == "www.sec.gov"
        name = request.url.path.rsplit("/", 1)[1]
        if name == "form-13f-data-sets":
            links = "".join(f'<a href="/files/some/{f}_form13f.zip">x</a>' for f in files)
            return httpx.Response(200, text=links + '<a href="https://example.com/2024q1_form13f.zip">x</a>')
        asked.append(name.removesuffix("_form13f.zip"))
        return httpx.Response(200, content=packed(files[asked[-1]]))

    monkeypatch.setattr(get_settings(), "sec_contact", "Test test@example.com")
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


FACTS = "lakehouse.gld_holders.fct_holding"


def test_from_the_files_to_gold(sec):
    files, asked, run = sec
    files[AUTUMN][0] = report(1, Q3, {AAA: 1500, CCC: 200, (AAA, "Put"): 50}, filed=dt.date(2025, 11, 14))
    ctx = run()
    assert asked == [AUTUMN, SUMMER]
    assert ctx.rows("SELECT * FROM lakehouse.gld_holders.dim_manager WHERE manager_id IN ('0000000001','0000000006')")[
        :2
    ] == [
        ("0000000001", "FUND 1", "NEW YORK", "NY", "New York", "Northeast", "USA", "United States", Q2, Q3),
        ("0000000006", "FUND 6", "NEW YORK", None, "Ontario", None, "CAN", "Canada", Q2, Q3),
    ]
    assert ctx.rows(f"SELECT issuer, class FROM lakehouse.gld_holders.dim_security WHERE security_id = '{AAA}'") == [
        ('"AAA" INC', "COM")
    ]
    rows = ctx.rows(
        "SELECT security_id, position, shares, value_usd, share_of_portfolio_pct, change_shares, change "
        f"FROM {FACTS} WHERE manager_id = '0000000001' AND period_end = DATE '{Q3}' ORDER BY 1, 2"
    )
    assert rows == [
        (AAA, "Put", 50, 5000, None, 50, "New"),
        (AAA, "Shares", 1500, 150_000, pytest.approx(100 * 150 / 151), 500, "More"),
        (BBB, "Shares", 0, 0, 0, -100, "Sold"),
        (CCC, "Shares", 200, 1000, pytest.approx(100 / 151), 0, "Same"),
    ]
    # Without a report of the quarter before, nobody knows what was bought.
    assert ctx.rows(f"SELECT DISTINCT change, change_shares FROM {FACTS} WHERE period_end = DATE '{Q2}'") == [
        ("Unknown", None)
    ]
    # The sixth one wrote thousands of dollars.
    assert ctx.rows(
        "SELECT value_usd, size_rank, positions, change_usd FROM lakehouse.gld_holders.fct_manager_quarter "
        f"WHERE manager_id = '0000000006' AND period_end = DATE '{Q3}'"
    ) == [(603_000, 1, 3, 0)]
    assert ctx.rows(
        "SELECT holders, shares_held, change_shares, buyers, sellers, puts_usd "
        f"FROM lakehouse.gld_holders.fct_security_quarter WHERE security_id = '{AAA}' AND period_end = DATE '{Q3}'"
    ) == [(6, 21_500, 500, 1, 0, 5000)]


def test_amendments(sec):
    files, _, run = sec
    late = dt.date(2025, 11, 20)
    files[AUTUMN] += [
        report(11, Q3, {AAA: 7000}, filed=late, kind="13F-HR/A", amendment="RESTATEMENT", manager=1),
        report(12, Q3, {BBB: 900}, filed=late, kind="13F-HR/A", amendment="NEW HOLDINGS", manager=2),
        report(13, Q3, {}, filed=late, kind="13F-NT"),
        report(14, dt.date(2020, 3, 31), {AAA: 1}, filed=late),
    ]
    ctx = run()
    held = (
        "SELECT security_id, shares FROM lakehouse.slv_holders.holdings "
        "WHERE manager_id = '{}' AND period_end = DATE '{}'"
    )
    assert ctx.rows(held.format("0000000001", Q3)) == [(AAA, 7000)]
    assert sorted(ctx.rows(held.format("0000000002", Q3))) == [(AAA, 2000), (BBB, 1000), (CCC, 200)]
    # A notice has no holdings, and a late report about a quarter without its file waits in Bronze.
    assert ctx.rows("SELECT count(DISTINCT manager_id), count(DISTINCT period_end) FROM " + FACTS) == [(6, 2)]


def test_a_share_split_is_no_purchase(sec):
    files, _, run = sec
    split = quarter(Q3, dt.date(2025, 11, 14), factor=10)
    files[AUTUMN] = [
        (a, b, [(*r[:6], round(r[6] / 10), *r[7:]) if r[4] == AAA else r for r in rows]) for a, b, rows in split
    ]
    ctx = run()
    assert ctx.rows(f"SELECT DISTINCT change FROM {FACTS} WHERE period_end = DATE '{Q3}'") == [("Same",)]


def test_a_second_run_loads_only_what_is_new(sec):
    files, asked, run = sec
    first = run(quarters=1)
    assert asked == [AUTUMN] and first.outcomes[0].rows_out == 18
    second = run()
    assert asked == [SUMMER]
    # The newest quarter is calculated again, because the one before it is there now.
    assert second.rows(f"SELECT DISTINCT change FROM {FACTS} WHERE period_end = DATE '{Q3}'") == [("Same",)]
    third = run()
    assert asked == [] and [o.rows_out for o in third.outcomes] == [0, 0, 0]


def test_a_row_that_is_far_off_is_set_aside(sec):
    files, _, run = sec
    head, cover, rows = files[AUTUMN][1]
    rows[1] = (*rows[1][:6], 999_999_999, *rows[1][7:])
    files[AUTUMN] += [report(n, Q3, {AAA: 10, BBB: 10, CCC: 10}, filed=dt.date(2025, 11, 1)) for n in range(20, 26)]
    ctx = run()
    assert ctx.rows("SELECT manager_id, security_id, reason FROM lakehouse.slv_holders.rejects") == [
        ("0000000002", BBB, "a price far from that of the others")
    ]
    files[AUTUMN] = [report(n, Q3, {AAA: 10, "short": 10}, filed=dt.date(2025, 11, 1)) for n in range(1, 4)]
    files["01dec2025-28feb2026"] = files.pop(AUTUMN)
    with pytest.raises(DataQualityError, match="broke a rule"):
        run()


def test_files_of_other_formats():
    assert [source.last_day(n) for n in ("01dec2025-28feb2026", "2023q4", "2023q1", "readme")] == [
        dt.date(2026, 2, 28),
        dt.date(2023, 12, 31),
        dt.date(2023, 3, 31),
        None,
    ]
    empty = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<html>")))
    with pytest.raises(SourceError, match="names no file"):
        source.listed(empty, "https://www.sec.gov")


def test_parameters(monkeypatch, sec):
    _, _, run = sec
    with pytest.raises(DataQualityError, match="no file"):
        run(end_year=2014)
    for wrong in ({"quarters": 0}, {"end_year": 2012}):
        with pytest.raises(ValueError):
            mod.check(mod.pipeline.resolve_params(wrong))
    assert mod.quarter_before(Q3) == Q2 and mod.quarter_before(dt.date(2025, 3, 31)) == dt.date(2024, 12, 31)
    monkeypatch.setattr(get_settings(), "sec_contact", None)
    with pytest.raises(ValueError, match="OLH_SEC_CONTACT"):
        mod.check(mod.pipeline.resolve_params({}))
