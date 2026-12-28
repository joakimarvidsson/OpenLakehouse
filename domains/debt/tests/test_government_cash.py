"""The pipeline on daily money (ADR-0251) on the Treasury's own lines of 2005, 2022, 2023, 2025 and 2026."""

from __future__ import annotations

import datetime as dt

import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_debt import flows as mod
from openlakehouse_debt.flows_names import FINANCING, THEMES, theme
from pyiceberg.catalog.sql import SqlCatalog
from test_debt import RECORDS, Ctx

LINES = RECORDS["deposits_withdrawals_operating_cash"]
G = "lakehouse.gld_government_cash"


@pytest.fixture
def cat(tmp_path):
    return SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")


def run(cat, lines=LINES):
    asked = []

    def answer(r: httpx.Request) -> httpx.Response:
        q = r.url.params
        since, page, size = q["filter"].rsplit(":", 1)[1], int(q["page[number]"]), int(q["page[size]"])
        asked.append(since)
        hit = [x for x in lines if x["record_date"] >= since]
        pages = -(-len(hit) // size)
        return httpx.Response(200, json={"data": hit[(page - 1) * size : page * size], "meta": {"total-pages": pages}})

    ctx = Ctx(cat, {})
    ctx.out = [mod.ingest(ctx, httpx.MockTransport(answer), 0), mod.refine(ctx), mod.build_gold(ctx)]
    ctx.asked = asked
    return ctx


def test_a_day_without_new_debt_and_against_the_statement(cat):
    ctx = run(cat)
    day = "2026-12-22"
    # The statement of this day has total deposits and withdrawals with the debt in them; here they are without
    raw = [r for r in LINES if r["record_date"] == day and "Total" not in r["account_type"]]
    way = {
        d: sum(
            float(r["transaction_today_amt"])
            for r in raw
            if r["transaction_type"] == d
            and not r["transaction_catg"].startswith(("Public Debt Cash", "Sub-Total"))
            and theme(d, _name(r)) != FINANCING
        )
        for d in ("Deposits", "Withdrawals")
    }
    assert ctx.rows(
        f"SELECT fiscal_year, income_usd / 1e6, spending_usd / 1e6, customs_usd / 1e6 FROM {G}.fct_day "
        f"WHERE day = '{day}'"
    ) == [(2027, pytest.approx(way["Deposits"]), pytest.approx(way["Withdrawals"]), 18642.0)]
    assert way == {"Deposits": 29867.0, "Withdrawals": 17798.0}
    assert all(ctx.checks[c] for c in ctx.checks if c != "no week is missing"), ctx.checks


def _name(r):
    other = r["transaction_catg"] in ("Other Deposits", "Other Withdrawals")
    return r["transaction_catg_desc"] if other else r["transaction_catg"]


def test_a_month_that_is_not_over_is_compared_with_the_same_days(cat):
    ctx = run(cat)
    by_hand = {
        year: sum(
            float(r["transaction_today_amt"])
            for r in LINES
            if f"{year}-12-01" <= r["record_date"] <= f"{year}-12-23"
            and r["transaction_type"] == "Deposits"
            and "Customs" in _name(r)
        )
        for year in (2025, 2026)
    }
    ((usd, before, over),) = ctx.rows(
        f"SELECT usd / 1e6, year_before_usd / 1e6, is_complete FROM {G}.fct_theme_month "
        "WHERE month = '2026-12-01' AND theme = 'Customs duties'"
    )
    assert (usd, before, over) == (pytest.approx(by_hand[2026]), pytest.approx(by_hand[2025]), False)
    assert before > 0
    # The month a year ago has all its days in its own row
    ((whole,),) = ctx.rows(
        f"SELECT usd / 1e6 FROM {G}.fct_theme_month WHERE month = '2025-12-01' AND theme = 'Customs duties'"
    )
    assert whole >= before
    shares = ctx.rows(
        f"SELECT direction, round(sum(share_pct)) FROM {G}.fct_theme_year WHERE fiscal_year = 2026 GROUP BY ALL"
    )
    assert sorted(shares) == [("Deposits", 100.0), ("Withdrawals", 100.0)]


def test_each_line_of_a_day_joins_to_its_name(cat):
    ctx = run(cat)
    facts, joined = ctx.rows(
        f"SELECT count(*) FROM {G}.fct_item_day UNION ALL SELECT count(*) FROM {G}.fct_item_day f "
        f"JOIN {G}.dim_item d ON d.item_id = f.item_id AND d.item = f.item"
    )
    assert facts == joined and facts[0] > 15000
    assert ctx.rows(f"SELECT DISTINCT theme FROM {G}.dim_item WHERE item = 'NASA'") == [("Other",)]


def test_tariffs_paid_back_stand_beside_the_tariffs_taken_in(cat):
    # The small model added up customs_usd for "paid back", because no column of the day said it (ADR-0251)
    ctx = run(cat)
    back = sum(
        float(r["transaction_today_amt"])
        for r in LINES
        if r["transaction_type"] == "Withdrawals"
        and "2026-05-01" <= r["record_date"] <= "2026-09-30"
        and "Customs" in _name(r)
    )
    sums = f"SELECT sum(customs_paid_out_usd) / 1e6 FROM {G}.fct_day WHERE day BETWEEN '2026-05-01' AND '2026-09-30'"
    assert ctx.rows(sums) == [(pytest.approx(back),)] and 140_000 < back < 146_000
    a, b = ctx.rows(
        "SELECT sum(customs_paid_out_usd), max_by(customs_paid_out_12m_usd, day) "
        f"FROM {G}.fct_day WHERE day > '2025-12-23'"
    )[0]
    assert a == pytest.approx(b)


def test_later_only_the_newest_year_is_asked_and_nothing_gets_lost(cat):
    first = run(cat)
    again = run(cat)
    assert set(first.asked) == {"2005-01-01"} and set(again.asked) == {"2026-01-01"}
    count = f"SELECT count(*), sum(usd) FROM {G}.fct_item_day"
    assert first.rows(count) == again.rows(count)
    with pytest.raises(DataQualityError, match="lines since 2026"):
        run(cat, [r for r in LINES if r["record_date"] < "2026-12-01"])


def test_lines_that_do_not_add_up_change_nothing(cat):
    run(cat)
    count = f"SELECT count(*), sum(income_usd) FROM {G}.fct_day"
    big = next(r for r in LINES if r["record_date"] == "2026-12-22" and _name(r) == "SSA - Benefits Payments")
    wrong = [{**r, "transaction_today_amt": "900000"} if r is big else r for r in LINES]
    before = Ctx(cat, {}).rows(count)
    with pytest.raises(DataQualityError, match="not the total"):
        run(cat, wrong)
    assert Ctx(cat, {}).rows(count) == before


@pytest.mark.parametrize(
    ("direction", "item", "about"),
    [
        ("Withdrawals", "Social Security Benefits (EFT)", "Social Security"),
        ("Withdrawals", "SSA - Benefits Payments", "Social Security"),
        ("Withdrawals", "DHS - Customs & Border Protection (CBP)", "Customs refunds and border agency"),
        ("Withdrawals", "Interest on Treasury Securities", "Interest on the debt"),
        ("Deposits", "DHS - Customs and Certain Excise Taxes", "Customs duties"),
        ("Deposits", "Taxes - Withheld Individual/FICA", "Income and payroll taxes"),
        ("Deposits", "Public Debt Cash Issues (Table IIIB)", FINANCING),
        ("Withdrawals", "NASA", "Other"),
    ],
)
def test_themes_stay_the_same_when_the_treasury_renames_a_line(direction, item, about):
    assert theme(direction, item) == about


def test_every_theme_is_there(cat):
    ctx = run(cat)
    there = set(ctx.rows(f"SELECT DISTINCT direction, theme FROM {G}.dim_item"))
    assert set(THEMES) <= there
    newest = ctx.rows(f"SELECT max(day) FROM {G}.fct_day")
    assert newest == [(dt.date(2026, 12, 23),)]
