"""The foreign holdings pipeline on files recorded from the US Treasury: every country, August 2025 to October 2026,
values unchanged. ``live.py`` asks the Treasury itself."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_holdings import pipeline as mod
from openlakehouse_holdings import source
from openlakehouse_holdings.countries import COUNTRIES, GROUPS, REGION_TOTALS, TOTALS
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/treasury_holdings.zip") as z:
    FILES = {name: z.read(name) for name in source.FILES.values()}
DEBT = source.FILES["us_treasuries"]
GOLD = "lakehouse.gld_foreign_holdings"
BUILT = (
    f"SELECT count(*), sum(treasuries_usd::DECIMAL(38, 2)), "
    f"sum(stocks_usd::DECIMAL(38, 2)), sum(stocks_held_by_us_usd::DECIMAL(38, 2)) FROM {GOLD}.fct_country_month"
)
NEWEST = "month_end = DATE '2026-10-31'"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "foreign_holdings_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges, self.logs = {}, [], []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        self.logs.append(message)

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(**files):
        def answer(r: httpx.Request) -> httpx.Response:
            name = r.url.path.rsplit("/", 1)[1]
            return httpx.Response(200, content=files.get(name.split(".")[0], FILES[name]))

        ctx = Ctx(cat, {})
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


def edited(old: str, new: str, name: str = DEBT) -> bytes:
    """A file with one part changed wherever it is, as in another edition."""
    out, n = re.subn(old, new, FILES[name].decode("latin-1"))
    assert n
    return out.encode("latin-1")


def test_figures_are_those_of_the_treasury(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    top = ctx.rows(
        "SELECT d.country_name, round(f.treasuries_usd / 1e9, 1), f.treasuries_share_pct "
        f"FROM {GOLD}.fct_country_month f JOIN {GOLD}.dim_country d USING (country_code) "
        f"WHERE NOT d.is_group AND f.{NEWEST} ORDER BY f.treasuries_usd DESC LIMIT 3"
    )
    # The Treasury's own list of major holders has the same: 1,094.0, 944.9 and 558.7 billion dollars.
    assert top == [
        ("Japan", 1094.0, 11.73),
        ("United Kingdom", 944.9, 10.13),
        ("China, Mainland", 558.7, 5.99),
    ]
    assert ctx.rows(
        f"SELECT treasuries_usd, stocks_usd, stocks_held_by_us_usd FROM {GOLD}.fct_country_month "
        f"WHERE country_code = 'WLD' AND {NEWEST}"
    ) == [(9326013e6, 24799938e6, 16296177e6)]
    assert ctx.rows(f"SELECT sector, treasuries_usd FROM {GOLD}.fct_sector_month WHERE {NEWEST} ORDER BY 1") == [
        ("official", 3700721e6),
        ("private", 9326013e6 - 3700721e6),
    ]


def test_a_year_is_compared_with_the_same_month(run):
    ctx = run()
    ((now, change),) = ctx.rows(
        "SELECT treasuries_usd, treasuries_change_1y_usd "
        f"FROM {GOLD}.fct_country_month WHERE country_code = 'CHN' AND {NEWEST}"
    )
    ((before,),) = ctx.rows(
        f"SELECT treasuries_usd FROM {GOLD}.fct_country_month "
        "WHERE country_code = 'CHN' AND month_end = DATE '2025-10-31'"
    )
    assert change == now - before and before > 5e11
    assert ctx.rows(
        f"SELECT count(treasuries_change_1y_usd) FROM {GOLD}.fct_country_month WHERE month_end < DATE '2026-08-31'"
    ) == [(0,)]


def test_the_location_dimension_joins_to_every_fact(run):
    ctx = run()
    assert ctx.rows(
        f"SELECT country_code, country_name, is_group, region, tic_code FROM {GOLD}.dim_country "
        "WHERE country_code IN ('CHN', 'GGY', 'CAN', 'EMU', 'WLD') ORDER BY 1"
    ) == [
        ("CAN", "Canada", False, "Canada", "29998"),
        ("CHN", "China, Mainland", False, "Asia", "41408"),
        ("EMU", "Euro area", True, None, "16713"),
        ("GGY", "Guernsey", False, "Europe", "13006"),
        ("WLD", "World", True, None, "99996"),
    ]
    ((facts, countries),) = ctx.rows(f"SELECT count(*), count(DISTINCT country_code) FROM {GOLD}.fct_country_month")
    assert countries == len(COUNTRIES) + len(GROUPS)
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_country_month JOIN {GOLD}.dim_country USING (country_code)") == [
        (facts,)
    ]


def test_every_code_is_one_country():
    codes = [iso3 for iso3, _ in COUNTRIES.values()]
    assert len(codes) == len(set(codes)) and all(re.fullmatch("[A-Z]{3}", c) for c in codes)
    assert not TOTALS & set(COUNTRIES) and "29998" in REGION_TOTALS


def test_an_edition_is_stored_once_and_a_newer_one_replaces_values(run):
    first = run()
    count = "SELECT count(*), count(DISTINCT edition) FROM lakehouse.brz_foreign_holdings.holdings_raw"
    ((stored, _),) = first.rows(count)
    again = run()
    assert again.out[0].message == "these editions are loaded already" and again.rows(BUILT) == first.rows(BUILT)
    assert again.rows(count) == [(stored, 3)]
    stocks = f"SELECT stocks_usd FROM {GOLD}.fct_country_month WHERE country_code = 'JPN' AND {NEWEST}"
    old = again.rows(stocks)
    newer = run(slt_table1=edited(r"(Japan\t42609\t2026-10(?:\t[^\t]+){12})\t[^\t]+", r"\1\t5", "slt_table1.txt"))
    assert newer.rows(count)[0][1] == 4 and newer.rows(count)[0][0] < 2 * stored  # only the file that changed
    assert old != [(5e6,)] and newer.rows(stocks) == [(5e6,)]


@pytest.mark.parametrize(
    "old, new, reason",
    [
        (r"(Japan\t42609\t2026-09)\t\d+", r"\1\tx", "not a number"),
        (r"(Japan\t42609\t2026-09)\t\d+", r"\1\t-5", "impossible holding"),
        (r"(Greece\t11207\t2026)-09", r"\1-13", "unreadable month"),
        (r"Greece\t11207", "Atlantis\t11208", "unknown country"),
    ],
)
def test_bad_rows_are_set_aside(run, old, new, reason):
    ctx = run(slt_table3=edited(old, new))
    assert {r for (r,) in ctx.rows("SELECT reason FROM lakehouse.slv_foreign_holdings.rejects")} == {reason}


def test_values_that_the_treasury_does_not_publish_are_no_mistakes(run):
    ctx = run()
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_foreign_holdings.rejects") == [(0,)]
    assert ctx.rows("SELECT count(*) FROM lakehouse.brz_foreign_holdings.holdings_raw WHERE value = 'n.a.'") > [(0,)]


def test_figures_that_do_not_add_up_stop_the_run(run):
    before = run().rows(BUILT)
    for wrong in (
        edited(r"(\t69906\t[\d-]+)\t\d+", r"\1\t9999999"),  # a region
        edited(r"(\t\d{5}\t2026-\d\d\t\d+\t[^\t]+)\t\d+", r"\1\t9999999"),  # long-term debt
    ):
        with pytest.raises(DataQualityError, match="do not add up"):
            run(slt_table3=wrong)
        assert Ctx(run.catalog, {}).rows(BUILT) == before


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(BUILT)
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(slt_table3=edited(r"\t2026-", "\t2026/"))
    with pytest.raises(DataQualityError, match="has no rows"):
        run(slt_table3=b"country\tcountry_code\tdate\tfor_treas_pos\n")
    assert Ctx(run.catalog, {}).rows(BUILT) == before


def test_an_unknown_format_is_an_error():
    for body in (
        b"<html>maintenance</html>",
        b"country\tcode\n",
        b"",
        b"country\tcountry_code\tdate\ta\nx\t1\t2\t3\t4\n",
    ):
        with pytest.raises(source.SourceError, match="of the Treasury"):
            source.read(body, "us_treasuries")


def test_the_newest_month_is_the_one_of_the_files(run):
    ((newest,),) = run().rows(f"SELECT max(last_month) FROM {GOLD}.dim_country")
    assert newest == dt.date(2026, 10, 31)
