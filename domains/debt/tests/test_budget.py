"""The budget pipeline on the Treasury's own rows of July 2024 to November 2026 (ADR-0150). ``live.py`` asks the
Treasury itself."""

from __future__ import annotations

import copy
import datetime as dt

import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_debt import budget as mod
from openlakehouse_debt import source
from pyiceberg.catalog.sql import SqlCatalog
from test_debt import RECORDS, Ctx

LINES, CASH = "mts_table_9", "operating_cash_balance"
OWN = {n: RECORDS[n] for n in (LINES, CASH)}
TOTAL = "lakehouse.gld_budget.fct_budget_total_month"
MONTH = "lakehouse.gld_budget.fct_budget_month"


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    fetch = source.fetch

    def go(records=OWN, from_year=2024):
        asked = []

        def answer(r: httpx.Request) -> httpx.Response:
            q, name = r.url.params, r.url.path.rsplit("/", 1)[1]
            assert set(q["sort"].split(",")) <= set(q["fields"].split(","))  # the service answers 404 otherwise
            since = q["filter"].removeprefix("record_date:gte:")
            asked.append(f"{name} {since}")
            hit = [x for x in records[name] if x["record_date"] >= since]
            return httpx.Response(200, json={"data": hit, "meta": {"total-pages": 1}})

        monkeypatch.setattr(
            source, "fetch", lambda url, first, tables: fetch(url, first, httpx.MockTransport(answer), 0, tables)
        )
        ctx = Ctx(cat, {"from_year": from_year})
        ctx.out = [s.fn(ctx) for s in mod.pipeline.steps]
        ctx.asked = asked
        return ctx

    go.catalog = cat
    return go


@pytest.fixture
def data():
    return copy.deepcopy(OWN)


def test_the_deficit_is_the_one_that_the_treasury_names(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows(
        f"SELECT fiscal_year, round(receipts_12m_usd / 1e9), round(spending_12m_usd / 1e9), "
        f"round(balance_12m_usd / 1e9), interest_share_of_receipts_pct FROM {TOTAL} WHERE month(month_end) = 9 "
        "ORDER BY 1"
    ) == [
        (2024, 4919.0, 6752.0, -1833.0, 17.92),
        (2025, 5235.0, 7010.0, -1775.0, 18.54),
        (2026, 5403.0, 7396.0, -1992.0, 19.46),
    ]
    # Twelve months are the sum since October, the year before, and not the part of it up to the same month.
    assert ctx.rows(f"SELECT round(balance_12m_usd / 1e9) FROM {TOTAL} WHERE month_end = '2026-11-30'") == [(-2121.0,)]
    # Without the months of a year before, the sum is empty, and not wrong.
    assert ctx.rows(f"SELECT balance_12m_usd FROM {TOTAL} WHERE month_end = '2024-08-31'") == [(None,)]


def test_each_amount_joins_to_its_line(run):
    ctx = run()
    q = (
        "SELECT line, side, line_group, round(amount_usd / 1e9, 1), round(last_12m_usd / 1e9), change_1y_pct "
        f"FROM {MONTH} JOIN lakehouse.gld_budget.dim_budget_line USING (line_key) "
        "WHERE month_end = '{}' AND line_key = '{}'"
    )
    assert ctx.rows(q.format("2026-06-30", "customs_duties")) == [
        ("Customs Duties", "Receipts", "Customs duties", -25.6, 250.0, None)  # more was paid back than came in
    ]
    assert ctx.rows(q.format("2026-11-30", "net_interest")) == [
        ("Net Interest", "Spending", "Interest", 107.1, 1083.0, 9.48)
    ]
    # No amount is lost in the join, and every line has an explanation.
    ((facts, joined, unnamed),) = ctx.rows(
        f"SELECT (SELECT count(*) FROM {MONTH}), count(*), count(*) FILTER (meaning IS NULL) "
        f"FROM {MONTH} JOIN lakehouse.gld_budget.dim_budget_line USING (line_key)"
    )
    assert facts == joined == 29 * 28 and unnamed == 0


def test_the_cash_of_each_day_under_all_names_of_the_account(run, data):
    old = {"close_today_bal": "215160", "open_today_bal": "173745"}
    data[CASH] += [
        {"record_date": "2021-09-30", "account_type": "Federal Reserve Account", **old},
        {"record_date": "2021-09-30", "account_type": "Short-Term Cash Investments (Table V)", **old},
        {"record_date": "2021-10-01", "account_type": "Treasury General Account (TGA)", **old},
    ]
    rows = run(data, from_year=2021).rows(
        "SELECT record_date, cash_usd, change_1d_usd, change_1y_usd FROM lakehouse.gld_budget.fct_cash_day ORDER BY 1"
    )
    assert rows[:2] == [
        (dt.date(2021, 9, 30), 215_160e6, None, None),
        (dt.date(2021, 10, 1), 215_160e6, 0.0, None),
    ]
    assert rows[-1] == (dt.date(2026, 12, 23), 872_525e6, -33_243e6, 48_086e6)


def test_lines_that_do_not_add_up_stop_the_run_and_leave_gold_alone(run, data):
    q = f"SELECT * FROM {MONTH} ORDER BY ALL"
    before = run().rows(q)
    row = next(r for r in data[LINES] if r["classification_desc"] == "Medicare" and r["record_date"] == "2026-11-30")
    row["current_month_rcpt_outly_amt"] = "1.00"
    with pytest.raises(DataQualityError, match="do not fit together"):
        run(data)
    assert Ctx(run.catalog, {}).rows(q) == before


@pytest.mark.parametrize(
    "name, change, reason",
    [
        (CASH, {"open_today_bal": "null"}, "not a number"),
        (CASH, {"open_today_bal": "-5"}, "impossible amount"),
        (CASH, {"record_date": "2026-99-99"}, "unreadable date"),
    ],
)
def test_bad_rows_are_set_aside(run, data, name, change, reason):
    next(r for r in data[name] if r["account_type"].endswith("Closing Balance")).update(change)
    ctx = run(data)
    assert ctx.rows("SELECT dataset, reason FROM lakehouse.slv_budget.rejects") == [("cash", reason)]


def test_a_new_line_gets_into_the_dimension_by_itself(run, data):
    for r in data[LINES]:
        if r["classification_desc"] == "Energy":
            r["classification_desc"] = "Energy and Fusion"
    assert run(data).rows(
        "SELECT line, line_group, meaning FROM lakehouse.gld_budget.dim_budget_line "
        "WHERE line_key = 'energy_and_fusion'"
    ) == [("Energy and Fusion", "Other spending", None)]


def test_a_later_run_asks_for_two_years_and_changes_nothing(run):
    q = f"SELECT * FROM {MONTH} ORDER BY ALL"
    first = run(from_year=None)
    again = run(from_year=None)
    assert first.asked == [f"{LINES} 2005-01-01", f"{CASH} 2005-01-01"]
    assert again.asked == [f"{LINES} 2025-01-01", f"{CASH} 2025-01-01"]
    assert again.rows(q) == first.rows(q)


def test_a_missing_month_is_a_warning(run, data):
    data[LINES] = [r for r in data[LINES] if r["record_date"] != "2025-03-31"]
    assert run(data).checks["no month is missing"] is False


def test_years_are_checked():
    mod.check({"from_year": None})
    with pytest.raises(ValueError, match="from 2005"):
        mod.check({"from_year": 2004})
