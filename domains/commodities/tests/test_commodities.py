"""The commodities pipeline on real prices of eight commodities, taken from the World Bank's workbook of December 2026
(CC BY 4.0). ``live.py`` asks the World Bank itself."""

from __future__ import annotations

import datetime as dt
import io
import re
from pathlib import Path

import duckdb
import httpx
import openpyxl
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_commodities import pipeline as mod
from openlakehouse_commodities import source
from openlakehouse_commodities.series import SERIES, known
from pyiceberg.catalog.sql import SqlCatalog

BOOK = (Path(__file__).parents[3] / "infra/compose/fixtures/world_bank_prices.xlsx").read_bytes()
PAGE = f'<p><a class="x" href="/en/doc/1&amp;2/related/{source.FILE}">Monthly prices</a></p>'
GOLD = "SELECT * FROM lakehouse.gld_commodities.fct_commodity_month ORDER BY commodity, month"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "commodities_medallion"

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


def served(book, asked=None):
    def answer(request):
        if asked is not None:
            asked.append(str(request.url))
        if request.url.path.endswith(".xlsx"):
            return httpx.Response(200, content=book)
        return httpx.Response(200, text=PAGE)

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    fetch = source.fetch

    def go(book=BOOK):
        monkeypatch.setattr(source, "fetch", lambda url: fetch(url, served(book), 0))
        ctx = Ctx(cat, {})
        ctx.out = [s.fn(ctx) for s in mod.pipeline.steps]
        return ctx

    go.catalog = cat
    return go


def edited(change):
    """The workbook after ``change(prices sheet)``."""
    book = openpyxl.load_workbook(io.BytesIO(BOOK))
    change(book["Monthly Prices"])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def cell(sheet, name, month):
    column = next(c for c in range(2, 10) if sheet.cell(5, c).value.strip() == name)
    row = next(r for r in range(7, sheet.max_row + 1) if sheet.cell(r, 1).value == month)
    return sheet.cell(row, column)


def test_prices_become_facts_with_their_commodity(run):
    ctx = run()
    first, last = dt.date(2008, 1, 1), dt.date(2026, 11, 1)
    assert ctx.rows(
        "SELECT commodity, commodity_name, commodity_group, unit, left(description, 24), futures_market_code, "
        "first_month, last_month, months FROM lakehouse.gld_commodities.dim_commodity"
    ) == [
        (
            "coffee_arabica",
            "Coffee, Arabica",
            "Beverages",
            "$/kg",
            "Coffee, Arabica (ICO), I",
            "083731",
            first,
            last,
            227,
        ),
        ("copper", "Copper", "Metals and minerals", "$/mt", "Copper (LME), grade A, m", "085692", first, last, 227),
        (
            "crude_oil_brent",
            "Crude oil, Brent",
            "Energy",
            "$/bbl",
            "Crude oil, UK Brent 38` ",
            "06765T",
            first,
            last,
            227,
        ),
        ("crude_oil_wti", "Crude oil, WTI", "Energy", "$/bbl", "Crude oil, US, West Texa", "067651", first, last, 227),
        ("gold", "Gold", "Precious metals", "$/troy oz", "Gold, spot average of da", "088691", first, last, 227),
        ("maize", "Maize", "Grains", "$/mt", "Maize (U.S.), no. 2, yel", "002602", first, last, 227),
        ("rice_thai_25", "Rice, Thai 25%", "Grains", "$/mt", "Rice (Thailand), 25% bro", None, first, last, 222),
        ("wheat_us_hrw", "Wheat, US HRW", "Grains", "$/mt", "Wheat (U.S.), no. 2 hard", "001612", first, last, 227),
    ]
    assert ctx.rows(
        "SELECT price, round(change_1m, 4), round(change_12m, 4) FROM lakehouse.gld_commodities.fct_commodity_month "
        f"WHERE commodity = 'gold' AND month = DATE '{last}'"
    ) == [(3821.0, round(3821 / 4105 - 1, 4), -0.0651)]
    joined = "lakehouse.gld_commodities.fct_commodity_month JOIN lakehouse.gld_commodities.dim_commodity"
    assert ctx.rows(f"SELECT count(*) FROM {joined} USING (commodity)") == [(7 * 227 + 222,)]
    assert (
        ctx.rows(
            "SELECT commodity, round(avg(index_2010), 6) FROM lakehouse.gld_commodities.fct_commodity_month "
            "WHERE year(month) = 2010 GROUP BY 1 HAVING round(avg(index_2010), 6) <> 100"
        )
        == []
    )
    assert all(ctx.checks.values()), ctx.checks


def test_errors_in_the_workbook_are_set_aside_and_leave_a_gap(run):
    ctx = run()
    # They really are in the World Bank's edition of December 2026.
    assert ctx.rows("SELECT month, price, reason FROM lakehouse.slv_commodities.rejects") == [
        ("2008M02", "#VALUE!", "not a number"),
        *[(f"2008M0{m}", "0", "non-positive price") for m in (3, 4, 5, 6)],
    ]
    q = (
        "SELECT month, change_1m IS NULL, change_12m IS NULL FROM lakehouse.gld_commodities.fct_commodity_month "
        "WHERE commodity = 'rice_thai_25' AND month IN (DATE '2008-07-01', DATE '2008-08-01', DATE '2009-03-01') "
        "ORDER BY 1"
    )
    assert [r[1:] for r in ctx.rows(q)] == [(True, True), (False, True), (False, True)]


def test_the_same_edition_is_stored_once_and_a_correction_replaces_prices(run):
    first = run()
    assert run().out[0].rows_out == 0 and first.rows(GOLD) == run().rows(GOLD)
    before = first.rows(f"SELECT count(*) FROM lakehouse.{mod.PRICES_RAW}")

    def correct(sheet):  # under the same date
        cell(sheet, "Gold", "2026M11").value = 4000

    ctx = run(edited(correct))
    newest = "SELECT max(price) FROM lakehouse.gld_commodities.fct_commodity_month WHERE commodity = 'gold' AND "
    assert ctx.rows(newest + "month = DATE '2026-11-01'") == [(4000.0,)]
    assert ctx.rows(f"SELECT count(*) FROM lakehouse.{mod.PRICES_RAW}") == [(2 * before[0][0],)]  # both are kept
    assert len(ctx.rows(GOLD)) == len(first.rows(GOLD))


def test_a_month_without_a_price_is_no_mistake(run):
    def empty(sheet):
        cell(sheet, "Gold", "2026M11").value = "…"
        cell(sheet, "Copper", "2026M11").value = "..."
        cell(sheet, "Maize", "2026M11").value = None

    ctx = run(edited(empty))
    months = "SELECT commodity FROM lakehouse.gld_commodities.fct_commodity_month WHERE month = DATE '2026-11-01'"
    assert ctx.rows(months + " ORDER BY 1") == [
        ("coffee_arabica",),
        ("crude_oil_brent",),
        ("crude_oil_wti",),
        ("rice_thai_25",),
        ("wheat_us_hrw",),
    ]
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_commodities.rejects") == [(5,)]


def test_a_new_series_is_loaded_and_noted(run):
    def rename(sheet):
        sheet.cell(5, 2).value = "Lithium, China **"

    ctx = run(edited(rename))
    assert ctx.rows(
        "SELECT commodity, commodity_name, commodity_group, description, months "
        "FROM lakehouse.gld_commodities.dim_commodity WHERE commodity LIKE 'lithium%'"
    ) == [("lithium_china", "Lithium, China", "Not classified", None, 227)]
    assert [k for k, ok in ctx.checks.items() if not ok] == ["every series is known"]


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(GOLD)

    def broken(sheet):
        for r in range(7, 100):
            sheet.cell(r, 2).value = "n/a"

    def short(sheet):
        sheet.delete_rows(100, 200)

    for change in (broken, short):
        with pytest.raises(DataQualityError, match="broke a rule"):
            run(edited(change))
    assert Ctx(run.catalog, {}).rows(GOLD) == before
    assert run().rows(GOLD) == before  # the good edition is loaded again, though its rows were in Bronze before


def test_the_page_leads_to_the_workbook():
    asked = []
    found = source.fetch("https://x.org/en/research", served(BOOK, asked), 0)
    assert asked == ["https://x.org/en/research", f"https://x.org/en/doc/1&2/related/{source.FILE}"]
    assert found.updated == "December 02, 2026" and len(found.prices) == 8 * 227
    asked.clear()
    source.fetch("https://mirror/prices.xlsx", served(BOOK, asked), 0)
    assert asked == ["https://mirror/prices.xlsx"]


def test_an_unknown_format_is_an_error():
    def no_months(sheet):
        sheet.delete_rows(5, 300)

    for book in (b"<html>maintenance</html>", edited(no_months)):
        with pytest.raises(source.SourceError, match="this pipeline knows"):
            source.fetch("https://x/prices.xlsx", served(book), 0)
    page = httpx.MockTransport(lambda r: httpx.Response(200, text="<html>moved</html>"))
    with pytest.raises(source.SourceError, match="no link to"):
        source.fetch("https://x/", page, 0)


def test_keys_are_unique_and_readable():
    keys = [s.key for s in SERIES.values()]
    assert len(set(keys)) == len(keys) and all(re.fullmatch(r"[a-z][a-z0-9_]+", k) for k in keys)
    assert known("Cobalt, 99.8%").key == "cobalt_99_8"
