"""The house prices pipeline on rows recorded from the FHFA: the country, its divisions, ten states and eight cities,
values unchanged. ``live.py`` asks the FHFA itself."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_housing import pipeline as mod
from openlakehouse_housing import source
from openlakehouse_housing.states import DIVISION_OF
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/fhfa_house_prices.zip") as z:
    FILE = z.read(source.FILE)
GOLD = "lakehouse.gld_house_prices"
BUILT = f"SELECT count(*), sum(price_index), sum(purchases_change_1y_pct) FROM {GOLD}.fct_place_quarter"
NEWEST = dt.date(2026, 9, 30)


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "house_prices_medallion"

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

    def go(body=FILE):
        def answer(r: httpx.Request) -> httpx.Response:
            assert r.url.path.endswith("/hpi_master.csv")
            return httpx.Response(200, content=body)

        ctx = Ctx(cat, {})
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


def edited(old: str, new: str) -> bytes:
    """The file with one part changed wherever it is, as in another edition."""
    out, n = re.subn(old, new, FILE.decode())
    assert n
    return out.encode()


def test_figures_are_those_of_the_fhfa(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    # 723.22 against 702.6 a year before, and 438.31 against 427.54 for sales alone.
    assert ctx.rows(
        "SELECT change_1y_pct, purchases_change_1y_pct, below_peak_pct "
        f"FROM {GOLD}.fct_place_quarter WHERE place_code = 'USA' ORDER BY quarter_end DESC LIMIT 1"
    ) == [(2.93, 2.52, 0.0)]
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_house_prices.rejects") == [(0,)]
    ((quarters, first),) = ctx.rows(
        f"SELECT count(*), min(quarter_end) FROM {GOLD}.fct_place_quarter WHERE place_code = 'USA'"
    )
    assert (quarters, first) == (207, dt.date(1975, 3, 31))


def test_places_can_be_compared(run):
    """The FHFA starts each index at 100 in another year. Here 2000 is 100 everywhere."""
    ctx = run()
    averages = ctx.rows(
        f"SELECT avg(price_index) FROM {GOLD}.fct_place_quarter WHERE year(quarter_end) = 2000 GROUP BY place_code"
    )
    assert len(averages) == 28 and all(abs(a - 100) < 0.01 for (a,) in averages)
    ((fell, when),) = ctx.rows(
        f"SELECT below_peak_pct, quarter_end FROM {GOLD}.fct_place_quarter WHERE place_code = 'NV' ORDER BY 1 LIMIT 1"
    )
    assert -65 < fell < -50 and 2011 <= when.year <= 2012  # Nevada after the housing bubble


def test_the_location_dimension_joins_to_every_fact(run):
    ctx = run()
    assert ctx.rows(
        "SELECT place_code, place_name, kind, state_code, state_codes, division_name, is_part_of_city "
        f"FROM {GOLD}.dim_place WHERE place_code IN ('28140', '35614', 'CA', 'DV_PAC', 'USA') ORDER BY 1"
    ) == [
        ("28140", "Kansas City, MO-KS", "metro", "MO", "MO, KS", "West North Central Division", False),
        (
            "35614",
            "New York-Jersey City-White Plains, NY-NJ",
            "metro",
            "NY",
            "NY, NJ",
            "Middle Atlantic Division",
            True,
        ),
        ("CA", "California", "state", "CA", "CA", "Pacific Division", False),
        ("DV_PAC", "Pacific Division", "division", None, None, "Pacific Division", False),
        ("USA", "United States", "country", None, None, None, False),
    ]
    for fact in ("fct_place_quarter", "fct_place_month"):
        ((facts,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact}")
        assert facts > 2000 and ctx.rows(
            f"SELECT count(*) FROM {GOLD}.{fact} JOIN {GOLD}.dim_place USING (place_code)"
        ) == [(facts,)]


def test_other_indexes_of_the_same_place_stay_in_bronze(run):
    ctx = run()
    bronze = "SELECT count(*) FROM lakehouse.brz_house_prices.index_raw WHERE"
    assert ctx.rows(f"{bronze} flavor = 'expanded-data'")[0][0] > 0
    assert ctx.rows(f"{bronze} index_type = 'developmental'")[0][0] > 0
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_place WHERE place_code = 'PR'") == [(0,)]
    assert ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_place_quarter WHERE place_code = 'CA' AND quarter_end = DATE '{NEWEST}'"
    ) == [(1,)]


def test_an_edition_is_stored_once_and_a_newer_one_replaces_values(run):
    first = run()
    count = "SELECT count(*), count(DISTINCT edition) FROM lakehouse.brz_house_prices.index_raw"
    ((stored, _),) = first.rows(count)
    again = run()
    assert again.out[0].message == "this edition is loaded already" and again.rows(BUILT) == first.rows(BUILT)
    assert again.rows(count) == [(stored, 1)]
    newer = run(edited(r"(all-transactions,quarterly,State,Texas,TX,2026,3),[\d.]+", r"\1,500.00"))
    assert newer.rows(count) == [(2 * stored, 2)]
    price = (
        f"SELECT price_index FROM {GOLD}.fct_place_quarter WHERE place_code = 'TX' ORDER BY quarter_end DESC LIMIT 1"
    )
    assert newer.rows(price) != [(None,)] and newer.rows(BUILT)[0][0] == again.rows(BUILT)[0][0]
    assert newer.rows(
        "SELECT max(index_value) FROM lakehouse.slv_house_prices.observations WHERE place_code = 'TX' "
        "AND measure = 'all' AND period_end = DATE '2026-09-30'"
    ) == [(500.0,)]


@pytest.mark.parametrize(
    "old, new, reason",
    [
        (r"(all-transactions,quarterly,State,Texas,TX,2026,3),[\d.]+", r"\1,-", "not a number"),
        (r"(all-transactions,quarterly,State,Texas,TX,2026,3),[\d.]+", r"\1,0", "impossible index"),
        (r"(all-transactions,quarterly,State,Texas,TX,2026),3", r"\1,5", "unreadable period"),
        (r"(all-transactions),quarterly(,State,Texas,TX,2026,3)", r"\1,weekly\2", "unknown frequency"),
        (r"(all-transactions,quarterly,State,Texas),TX(,2026,3)", r"\1,ZZ\2", "unknown state"),
        (r"(all-transactions,quarterly),State(,Texas,TX,2026,3)", r"\1,Planet\2", "unknown kind of place"),
    ],
)
def test_bad_rows_are_set_aside(run, old, new, reason):
    ctx = run(edited(old, new))
    assert ctx.rows("SELECT reason FROM lakehouse.slv_house_prices.rejects") == [(reason,)]


def test_figures_that_contradict_each_other_stop_the_run(run):
    before = run().rows(BUILT)
    for wrong in (
        edited(r"(all-transactions,quarterly,USA or Census Division,United States,USA,201\d,1),[\d.]+", r"\1,900"),
        edited(r"(purchase-only,monthly,USA or Census Division,United States,USA,201\d,1),[\d.]+,[\d.]+", r"\1,9,9"),
    ):
        with pytest.raises(DataQualityError, match="do not fit together"):
            run(wrong)
        assert Ctx(run.catalog, {}).rows(BUILT) == before


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(BUILT)
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(edited(",quarterly,State,", ",weekly,State,"))
    with pytest.raises(DataQualityError, match="has no rows"):
        run(FILE.splitlines(keepends=True)[0])
    assert Ctx(run.catalog, {}).rows(BUILT) == before


def test_an_unknown_format_is_an_error():
    for body in (b"<html>maintenance</html>", b"a,b\n1,2\n", b""):
        with pytest.raises(source.SourceError, match="of the FHFA"):
            source.read(body)


def test_every_state_has_one_division():
    assert len(DIVISION_OF) == 51 and len(set(DIVISION_OF.values())) == 9
