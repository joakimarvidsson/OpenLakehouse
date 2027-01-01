"""The moves pipeline on real rows: Delaware, the District of Columbia, Florida, Vermont and Wyoming since 2021, and the
files of all states, as the source has them. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_moves import pipeline as mod
from openlakehouse_moves import source
from openlakehouse_moves import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_moves.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name.removeprefix("irs-soi/"): z.read(name) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_moves", dt.date(2026, 12, 27)
CHANGED, LATER = "Thu, 19 Mar 2026 11:11:21 GMT", "Mon, 21 Dec 2026 11:11:21 GMT"
YEARS = (2021, 2022, 2023)


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, {"first_year": 2021} | params, f"r{id(self)}"
        self.checks = {}

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


def table(name: str) -> list[dict[str, str]]:
    """The rows of a file as the source has them, read without the code of the plugin."""
    return [{k.lower(): v for k, v in r.items()} for r in csv.DictReader(io.StringIO(FILES[name].decode("latin-1")))]


class Site:
    def __init__(self):
        self.files, self.changed, self.sent = dict(FILES), dict.fromkeys(FILES, CHANGED), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        if name not in self.files:
            return httpx.Response(404)
        if request.headers.get("if-modified-since") == self.changed[name]:
            return httpx.Response(304)
        self.sent.append(name)
        return httpx.Response(200, content=self.files[name], headers={"last-modified": self.changed[name]})

    def put(self, name: str, edit) -> None:
        self.files[name], self.changed[name] = edit(self.files[name]), LATER


@pytest.fixture
def run(tmp_path):
    def go(today: dt.date = TODAY) -> Ctx:
        ctx = Ctx(go.catalog)
        ctx.out = [
            mod.ingest(ctx, httpx.MockTransport(go.site), wait_s=0, today=today),
            mod.refine(ctx),
            mod.build_gold(ctx),
        ]
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


def test_the_balance_of_a_state_is_the_one_of_the_source(run):
    ctx = run()
    came, left = (
        {
            (r[f"{mine}_statefips"], r[f"{other}_state_name"]): (int(r["n1"]), int(r["n2"]), int(r["agi"]))
            for r in table(f"state{way}flow2223.csv")
        }
        for way, mine, other in (("in", "y2", "y1"), ("out", "y1", "y2"))
    )
    ours = ctx.rows(
        "SELECT came_people, left_people, net_people, net_income_usd, stayed_people, moved_within_state, "
        f"came_from_abroad, came_income_per_return, net_pct FROM {GOLD}.fct_state_year "
        "WHERE state_code = 'FL' AND year = 2023"
    )
    total, gone = came["12", "FL Total Migration-US"], left["12", "FL Total Migration-US"]
    stayed = came["12", "FL Non-migrants"][1]
    within = came["12", "FL Total Migration-Same State"][1]
    assert ours == [
        (
            total[1],
            gone[1],
            total[1] - gone[1],
            1000 * (total[2] - gone[2]),
            stayed,
            within,
            came["12", "FL Total Migration-Foreign"][1],
            round(1000 * total[2] / total[0]),
            round(100 * (total[1] - gone[1]) / (stayed + within + gone[1]), 2),
        )
    ]
    assert (
        ctx.rows(f"SELECT year, sum(net_people) FROM {GOLD}.fct_state_year GROUP BY 1 HAVING abs(sum(net_people)) > 50")
        == []
    )


def test_moves_between_two_places_are_those_of_the_source(run):
    ctx = run()
    rows = [r for r in table("countyinflow2223.csv") if int(r["y1_statefips"]) < 57 and int(r["n1"]) > 0]
    theirs = {
        (r["y1_statefips"] + r["y1_countyfips"], r["y2_statefips"] + r["y2_countyfips"]): (
            int(r["n1"]),
            int(r["n2"]),
            1000 * int(r["agi"]),
        )
        for r in rows
    }
    ours = {
        r[:2]: r[2:]
        for r in ctx.rows(
            f"SELECT from_county, to_county, returns, people, income_usd FROM {GOLD}.fct_county_move WHERE year = 2023"
        )
    }
    assert ours == {k: v for k, v in theirs.items() if k[0] != k[1]} and len(ours) > 4_000
    # Those who left are in another file: the numbers are the same.
    left = {
        (r["y1_statefips"] + r["y1_countyfips"], r["y2_statefips"] + r["y2_countyfips"]): int(r["n2"])
        for r in table("countyoutflow2223.csv")
        if int(r["y2_statefips"]) < 57
    }
    both = left.keys() & ours.keys()
    assert len(both) > 1_000 and all(left[k] == ours[k][1] for k in both)
    ((states, least),) = ctx.rows(f"SELECT count(DISTINCT from_state), min(returns) FROM {GOLD}.fct_state_move")
    assert states == 51 and least >= 10


def test_every_county_of_a_fact_has_a_name(run):
    ctx = run()
    for fact in ("fct_county_year", "fct_county_income_class", "fct_county_income_year"):
        assert (
            ctx.rows(f"SELECT DISTINCT county_code FROM {GOLD}.{fact} ANTI JOIN {GOLD}.dim_county USING (county_code)")
            == []
        )
    names = {r[0]: r[1:] for r in ctx.rows(f"SELECT county_code, county, state, is_current FROM {GOLD}.dim_county")}
    assert names["12086"] == ("Miami-Dade County", "Florida", True)
    assert names["11001"] == ("District of Columbia", "District of Columbia", True)
    for side in ("from_county", "to_county"):
        lost = f"SELECT count(*) FROM {GOLD}.fct_county_move ANTI JOIN {GOLD}.dim_county d ON d.county_code = {side}"
        assert ctx.rows(lost) == [(0,)]


def test_names_that_the_source_cuts_are_whole():
    con = duckdb.connect()
    con.execute(
        "CREATE TABLE flows AS SELECT * FROM (VALUES "
        "('09160', 'CT', 2022, 'came', 'stayed', 'Northwest Hills Planning Region Non-migrants'), "
        "('09190', 'CT', 2022, 'came', 'stayed', 'Western Connecticut Planning Regi Non-migrants'), "
        "('09130', 'CT', 2022, 'came', 'stayed', 'Lower Connecticut River Valley Pl Non-migrants'), "
        "('09180', 'CT', 2022, 'came', 'stayed', 'Southeastern Connecticut Planning Non-migrants'), "
        "('09001', 'CT', 2021, 'came', 'stayed', 'Fairfield County Non-migrants')) "
        "t(other_county_code, other_state_code, year, way, other, other_name)"
    )
    con.execute("CREATE TABLE groups AS SELECT 'CT' AS state_code, 'Connecticut' AS state, 2022 AS year")
    rows = con.sql(sql.COUNTY_SQL.format(flows="flows", groups="groups")).fetchall()
    assert [(r[1], r[6]) for r in rows] == [
        ("Fairfield County", False),
        ("Lower Connecticut River Valley Planning Region", True),
        ("Northwest Hills Planning Region", True),
        ("Southeastern Connecticut Planning Region", True),
        ("Western Connecticut Planning Region", True),
    ]


def test_figures_that_are_not_told_are_empty_and_rows_that_are_there_twice_count_once(run):
    lines = FILES["countyinflow2223.csv"].decode("latin-1").splitlines(keepends=True)
    row = next(line for line in lines if line.startswith("12,086,12,011,"))
    run.site.put("countyinflow2223.csv", lambda b: b + row.encode() + b"50,045,97,000,WY,Told by nobody,-1,-1,-1\n")
    ctx = run()
    query = (
        f"SELECT count(*) FROM {GOLD}.fct_county_move WHERE (year, from_county, to_county) = (2023, '12011', '12086')"
    )
    assert ctx.rows(query) == [(1,)]
    assert ctx.rows(
        "SELECT count(*) FROM lakehouse.slv_moves.county_flows WHERE returns < 0 OR people < 0 OR (returns IS NULL) <> "
        "(income_usd IS NULL)"
    ) == [(0,)]
    hidden = sum(int(r["n1"]) == -1 for r in table("countyinflow2223.csv") if r["y1_statefips"] == "98")
    assert ctx.rows(
        "SELECT count(*) FROM lakehouse.slv_moves.county_flows WHERE year = 2023 AND way = 'came' AND other = 'abroad' "
        "AND returns IS NULL"
    ) == [(hidden,)]


def test_ages_and_incomes_add_up(run):
    ctx = run()
    (theirs,) = (r for r in table("2223inmigall.csv") if r["state"] == "FL" and r["agi_stub"] == "0")
    assert ctx.rows(
        f"SELECT sum(came_people), sum(left_people), sum(stayed_people), sum(came_income_usd), count(*) "
        f"FROM {GOLD}.fct_state_group_year WHERE state_code = 'FL' AND year = 2023"
    ) == [
        (
            int(theirs["inflow_n2_0"]),
            int(theirs["outflow_n2_0"]),
            int(theirs["nonmig_n2_0"]),
            pytest.approx(1000 * int(theirs["inflow_y2_agi_0"]), rel=1e-5),  # rounded to thousands
            len(sql.AGES) * len(sql.INCOMES),
        )
    ]
    (rich,) = (r for r in table("2223inmigall.csv") if r["state"] == "FL" and r["agi_stub"] == "7")
    assert ctx.rows(
        f"SELECT came_people FROM {GOLD}.fct_state_group_year WHERE state_code = 'FL' AND year = 2023 "
        "AND age_group = '65 and over' AND income_group = '200,000 and more'"
    ) == [(int(rich["inflow_n2_6"]),)]


def test_incomes_of_a_county(run):
    ctx = run()
    theirs = [r for r in table("23incyallagi.csv") if r["statefips"] + r["countyfips"] == "56039"]
    returns, income = (sum(float(r[c]) for r in theirs) for c in ("n1", "a00100"))
    invested = sum(float(r[c]) for r in theirs for c in ("a00300", "a00600", "a01000"))
    top = next(float(r["n1"]) for r in theirs if r["agi_stub"] == "8")
    assert ctx.rows(
        "SELECT returns, income_usd, income_per_return, investments_usd, returns_from_200k, from_200k_pct "
        f"FROM {GOLD}.fct_county_income_year WHERE county_code = '56039' AND year = 2023"
    ) == [(returns, 1000 * income, round(1000 * income / returns), 1000 * invested, top, round(100 * top / returns, 2))]
    groups = ctx.rows(
        f"SELECT income_group FROM {GOLD}.fct_county_income_class WHERE county_code = '56039' AND year = 2023 "
        "ORDER BY income_rank"
    )
    assert [g for (g,) in groups] == [sql.LOSS, *sql.INCOMES]


def test_only_files_that_changed_are_loaded_again(run):
    first = run()
    assert len(run.site.sent) == len(FILES) and first.out[0].rows_out > 0
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed" and not run.site.sent
    run.site.put("stateinflow2122.csv", lambda b: b)
    ctx = run()
    assert run.site.sent == ["stateinflow2122.csv"]
    query = f"SELECT * FROM {GOLD}.fct_state_year ORDER BY 1, 2"
    assert ctx.rows(query) == first.rows(query)


def test_a_year_is_loaded_when_all_its_files_are_there(run):
    """2024 is not published. If it is there in part, it waits. A year that should be there by now is a warning, a
    hole between two years is an error, and so is a source that has no year (ADR-0260)."""
    run.site.files["countyinflow2324.csv"] = FILES["countyinflow2223.csv"]
    run.site.changed["countyinflow2324.csv"] = LATER
    ctx = run()
    assert ctx.rows(f"SELECT DISTINCT year FROM {GOLD}.fct_state_year ORDER BY 1") == [(y,) for y in YEARS]
    assert ctx.rows("SELECT max(part) FROM lakehouse.brz_moves.county_in_raw") == [("2023",)]
    late = next(k for k in ctx.checks if "the moves of 2023 are published" in k)
    assert ctx.checks[late] is True
    del run.site.files["2223inmigall.csv"]
    ctx = Ctx(run.catalog)
    mod.ingest(ctx, httpx.MockTransport(run.site), wait_s=0, today=TODAY)
    assert ctx.checks[late] is False, "2023 should be there in 2026"
    assert [v for k, v in ctx.checks.items() if "the incomes of 2023 are published" in k] == [True]
    del run.site.files["2122inmigall.csv"]
    run.site.files["2223inmigall.csv"] = FILES["2223inmigall.csv"]
    with pytest.raises(source.SourceError, match="2122inmigall.*but those of 2023 are there"):
        mod.ingest(Ctx(run.catalog), httpx.MockTransport(run.site), wait_s=0, today=TODAY)
    run.site.files.clear()
    with pytest.raises(source.SourceError, match="There is no file"):
        mod.ingest(Ctx(run.catalog), httpx.MockTransport(run.site), wait_s=0, today=TODAY)


@pytest.mark.parametrize(
    ("name", "edit", "says"),
    [
        ("countyinflow2223.csv", lambda b: b.replace(b",97,003,", b",95,003,"), "does not know"),
        ("stateoutflow2223.csv", lambda b: re.sub(rb",(\d+),(\d+)(\r?\n)", rb",9\1,\2\3", b), "differ"),
        ("2223inmigall.csv", lambda b: re.sub(rb"(?m)^12,FL,Florida,3,\d+,\d+", b"12,FL,Florida,3,1,1", b), None),
        ("2223inmigall.csv", lambda b: re.sub(rb"(?m)^12,FL,Florida,3,.*\n", b"", b), "do not add up"),
        ("23incyallagi.csv", lambda b: re.sub(rb"(?m)^12,FL,086,.*\n", b"", b), "do not add up to their state"),
    ],
)
def test_a_file_that_does_not_fit_stops_the_run_and_gold_stays(run, name, edit, says):
    before = run().rows(f"SELECT * FROM {GOLD}.fct_state_year ORDER BY 1, 2")
    run.site.put(name, edit)
    ctx = Ctx(run.catalog)
    mod.ingest(ctx, httpx.MockTransport(run.site), wait_s=0, today=TODAY)
    if says is None:  # The parts are what counts. A total over all ages of one income is not used.
        mod.refine(ctx)
        return
    with pytest.raises(DataQualityError, match=says):
        mod.refine(ctx)
    assert Ctx(run.catalog).rows(f"SELECT * FROM {GOLD}.fct_state_year ORDER BY 1, 2") == before


@pytest.mark.parametrize("edit", [lambda b: b.replace(b"n1,", b"number,", 1), lambda b: b"<html>closed</html>"])
def test_a_file_with_another_format_is_named(edit):
    site = Site()
    site.put("countyinflow2223.csv", edit)
    with (
        source.client(httpx.MockTransport(site)) as http,
        pytest.raises(source.SourceError, match=r"countyinflow2223.*another format"),
    ):
        source.load(http, "http://x", "county_in", 2023, wait_s=0)


def test_the_files_of_a_year():
    assert source.file_name("incomes", 2012) == "12cyallagi.csv"
    assert source.file_name("incomes", 2013) == "13incyallagi.csv"
    assert [source.file_name(kind, 2012) for kind in source.MOVES] == [
        "countyinflow1112.csv",
        "stateinflow1112.csv",
        "countyoutflow1112.csv",
        "stateoutflow1112.csv",
        "1112inmigall.csv",
    ]


@pytest.mark.parametrize("first", [2011, 2024, 3000])
def test_a_wrong_first_year_is_refused(first):
    with pytest.raises(ValueError, match="first_year"):
        mod.first_year({"first_year": first}, TODAY)
    assert mod.first_year({}, TODAY) == 2012
