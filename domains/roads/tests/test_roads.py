"""The roads pipeline on real rows: all deadly crashes of Delaware, the District of Columbia, Vermont and Wyoming in
eight years, and the recalls of a few campaigns and makers. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import zipfile
from collections import Counter
from pathlib import Path

import duckdb
import httpx
import pyarrow as pa
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_roads import pipeline as mod
from openlakehouse_roads import source
from openlakehouse_roads import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_roads.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_roads", dt.date(2026, 12, 27)
CHANGED = "Wed, 01 Apr 2026 19:46:56 GMT"
YEARS = [int(name.split("/")[3]) for name in FILES if "FARS" in name]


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


def path(year: int) -> str:
    return source.CRASH_FILE.format(year=year)


def table(year: int, file: str) -> list[dict[str, str]]:
    """The rows of a file as the source has them, read without the code of the plugin."""
    with zipfile.ZipFile(io.BytesIO(FILES[path(year)])) as z:
        (name,) = [n for n in z.namelist() if n.lower().endswith(f"/{file}") or n.lower() == file]
        return [
            {k.lower(): v for k, v in row.items()}
            for row in csv.DictReader(io.StringIO(z.read(name).decode("utf-8-sig")))
        ]


def changed(year: int, file: str, edit) -> bytes:
    """The ZIP file of a year, with other text in one of its files."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(FILES[path(year)])) as old, zipfile.ZipFile(out, "w") as new:
        for name in old.namelist():
            text = old.read(name)
            new.writestr(name, edit(text) if name.lower().endswith(file) else text)
    return out.getvalue()


class Site:
    def __init__(self):
        self.files, self.changed, self.sent = dict(FILES), dict.fromkeys(FILES, CHANGED), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path[1:]
        if name not in self.files:
            return httpx.Response(404)
        if request.headers.get("if-modified-since") == self.changed[name]:
            return httpx.Response(304)
        self.sent.append(name)
        return httpx.Response(200, content=self.files[name], headers={"last-modified": self.changed[name]})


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


def crashes_of(year: int) -> duckdb.DuckDBPyConnection:
    """People and crashes of one year, for the years between which the codes changed."""
    con = duckdb.connect()
    with source.client(httpx.MockTransport(Site())) as http:
        tables = source.crashes(http, "http://x", year, wait_s=0).tables
    empty = ", ".join(f"NULL::VARCHAR AS {c}" for c in source.CRASH_KINDS["alcohol"].kept.split())
    for kind in source.CRASH_KINDS:
        if kind in tables:
            con.register("t", tables[kind])
            columns = "* REPLACE" if kind == "crashes" else "*,"
            value = f"({year} AS year)" if kind == "crashes" else f"{year} AS year"
            con.execute(f"CREATE TABLE {kind}_raw AS SELECT {columns} {value} FROM t")
        else:
            con.execute(f"CREATE TABLE {kind}_raw AS SELECT {empty} WHERE false")
    con.execute(f"CREATE TABLE people AS {sql.PEOPLE_SQL}")
    con.execute(f"CREATE TABLE crashes AS {sql.CRASHES_SQL}")
    return con


def test_deaths_are_compared_with_the_people_of_the_same_states(run):
    """People as in gld_us_counties: the Census Bureau's estimates of 2024. Nothing for other years."""
    people = {("DE", 2024): 1051917, ("DC", 2024): 702250, ("VT", 2024): 648493, ("WY", 2024): 587618}
    table = pa.table(
        {
            "state_code": [*(s for s, _ in people), "TX"],
            "year": pa.array([*(y for _, y in people), 2024], pa.int32()),
            "population": [*people.values(), 31290831],
        }
    )
    rate = f"SELECT state_code, population, deaths, deaths_per_100k FROM {GOLD}.fct_state_year WHERE year = "
    assert {(r[1], r[3]) for r in run().rows(rate + "2024")} == {(None, None)}  # the counties have not run
    run.catalog.create_namespace("gld_us_counties")
    run.catalog.create_table("gld_us_counties.fct_state_year", table.schema).append(table)
    ctx = run()
    rows = ctx.rows(rate + "2024")
    assert {s: n for s, n, _, _ in rows} == {s: n for (s, _), n in people.items()}
    assert all(r == pytest.approx(100_000 * d / n, abs=0.005) for _, n, d, r in rows)
    assert {r[3] for r in ctx.rows(rate + "2023")} == {None}
    ((total, r),) = ctx.rows(f"SELECT population, deaths_per_100k FROM {GOLD}.fct_year WHERE year = 2024")
    assert total == sum(people.values())  # without Texas, whose crashes are not in these files
    assert r == pytest.approx(100_000 * sum(d for _, _, d, _ in rows) / total, abs=0.005)


def test_a_year_has_the_figures_of_the_source(run):
    ctx = run()
    ours = {
        r[0]: r[1:]
        for r in ctx.rows(
            f"SELECT year, crashes, deaths, pedestrian_deaths, cyclist_deaths, drunk_driver_deaths FROM {GOLD}.fct_year"
        )
    }
    assert list(ours) == [2021, 2022, 2023, 2024]
    for year, (crashes, deaths, on_foot, on_bicycle, drunk) in ours.items():
        rows = table(year, "accident.csv")
        fatals = {r["st_case"]: int(r["fatals"]) for r in rows}
        assert (crashes, deaths) == (len(rows), sum(fatals.values()))
        dead = Counter(r["per_typ"] for r in table(year, "person.csv") if r["inj_sev"] == "4")
        assert (on_foot, on_bicycle) == (dead["5"], dead["6"] + dead["7"])
        draws = {r["st_case"]: sum(int(r[f"a{i}"]) >= 8 for i in range(1, 11)) for r in table(year, "midrvacc.csv")}
        assert drunk == pytest.approx(sum(n / 10 * fatals[case] for case, n in draws.items()), abs=0.51)


def test_a_crash_tells_when_where_and_why(run):
    ctx = run()
    theirs = next(
        r
        for r in table(2023, "accident.csv")
        if r["state"] == "56" and r["lgt_cond"] == "2" and r["weather"] == "4" and int(r["hour"]) < 24
    )
    ((day, hour, state, county, lat, area, light, weather, deaths),) = ctx.rows(
        f"SELECT day, hour, state_code, county_code, latitude, area, light, weather, deaths FROM {GOLD}.fct_crash "
        f"WHERE crash_id = {2023_000000 + int(theirs['st_case'])}"
    )
    assert day == dt.date(2023, int(theirs["month"]), int(theirs["day"])) and hour == int(theirs["hour"])
    assert (state, county) == ("WY", f"56{int(theirs['county']):03}")
    assert lat == pytest.approx(float(theirs["latitude"]), abs=1e-4)
    assert (area, light, weather) == ({"1": "country", "2": "city"}[theirs["rur_urb"]], "dark", "snow")
    assert deaths == int(theirs["fatals"])


def test_a_state_has_its_name_beside_the_code(run):
    ctx = run()
    names = dict(ctx.rows(f"SELECT DISTINCT state_code, state_name FROM {GOLD}.fct_state_year"))
    assert names["WY"] == "Wyoming" and names["DC"] == "District of Columbia" and all(names.values())


def test_who_died_is_only_told_in_groups(run):
    ctx = run()
    ((total, groups),) = ctx.rows(f"SELECT sum(deaths), count(*) FROM {GOLD}.fct_deaths_year")
    assert total == sum(int(r["fatals"]) for year in range(2021, 2025) for r in table(year, "accident.csv")) > groups
    women = sum(r["inj_sev"] == "4" and r["sex"] == "2" for r in table(2024, "person.csv"))
    assert ctx.rows(f"SELECT sum(deaths) FROM {GOLD}.fct_deaths_year WHERE year = 2024 AND sex = 'female'") == [
        (women,)
    ]
    for namespace in ("brz_roads", "slv_roads", "gld_roads"):
        for ident in ctx.catalog.list_tables(namespace):
            names = {f.name for f in ctx.catalog.load_table(ident).schema().fields}
            assert not names & {"vin", "dr_zip", "race", "hispanic", "tway_id"}, ident
            if namespace != "brz_roads":
                assert not {"crash_id", "age_group"} <= names, ident


@pytest.mark.parametrize("year", YEARS)
def test_the_codes_of_each_time_mean_the_same(year):
    con = crashes_of(year)
    ((said, counted),) = con.sql("SELECT sum(deaths), sum(counted) FROM crashes").fetchall()
    assert said == counted == sum(int(r["fatals"]) for r in table(year, "accident.csv"))
    on_foot, on_bicycle = ("3", ("4",)) if year < 1982 else ("5", ("6", "7"))
    dead = [r for r in table(year, "person.csv") if r["inj_sev"] == "4"]
    ((pedestrians, cyclists, riders),) = con.sql(
        "SELECT sum(pedestrian_deaths), sum(cyclist_deaths), sum(motorcyclist_deaths) FROM crashes"
    ).fetchall()
    assert pedestrians == sum(r["per_typ"] == on_foot for r in dead) > 0
    assert cyclists == sum(r["per_typ"] in on_bicycle for r in dead)
    cycles = range(15, 19) if year < 1982 else range(20, 30) if year < 1991 else range(80, 90)
    assert riders == sum(r["per_typ"] in ("1", "2", "9") and int(r["body_typ"]) in cycles for r in dead) > 0
    ((area, light, weather, places, drunk, fast),) = con.sql(
        "SELECT count(area) / count(*), count(light) / count(*), count(weather) / count(*), "
        "count(latitude) / count(*), count(drunk_driver_pct), count(speeding) FROM crashes"
    ).fetchall()
    assert min(area, light) > 0.9 and weather > 0.8 and (places > 0.9 if year > 2001 else places == 0)
    assert (drunk > 0, fast > 0) == (year >= 1982, year >= 2009)
    assert {r[0] for r in con.sql("SELECT DISTINCT state_code FROM crashes").fetchall()} == {"DE", "DC", "VT", "WY"}


def test_ninety_nine_was_unknown_and_is_an_age_now():
    con = duckdb.connect()
    for year, age, group in ((2005, 99, None), (2009, 99, "75 and older"), (2024, 998, None), (2024, 14, "0-14")):
        con.execute(
            "CREATE OR REPLACE TABLE deaths_raw AS SELECT "
            f"{year} AS year, '1' AS st_case, '1' AS per_typ, '4' AS body_typ, '{age}' AS age, '1' AS sex"
        )
        assert con.sql(f"SELECT age_group FROM ({sql.PEOPLE_SQL})").fetchall() == [(group,)]


def test_renamed_counties_have_the_number_of_today():
    con = crashes_of(2005)
    con.execute(
        "UPDATE crashes_raw SET state = '12', county = '25' WHERE st_case = (SELECT min(st_case) FROM crashes_raw)"
    )
    con.execute("UPDATE crashes_raw SET county = '999' WHERE st_case = (SELECT max(st_case) FROM crashes_raw)")
    rows = con.sql(f"SELECT state_code, county_code FROM ({sql.CRASHES_SQL}) ORDER BY crash_id").fetchall()
    assert rows[0] == ("FL", "12086") and rows[-1] == ("WY", None)


def test_a_recall_has_its_models_and_its_defect(run):
    ctx = run()
    ((maker, kind, component, units, started, defect, makes),) = ctx.rows(
        "SELECT manufacturer, kind, component, units, started_by, defect, makes "
        f"FROM {GOLD}.fct_recall WHERE recall_id = '24V935000'"
    )
    assert (maker, kind, component, units) == ("Tesla, Inc.", "vehicle", "tires", 696281)
    assert (started, makes) == ("manufacturer", "TESLA") and "tire pressure monitoring" in defect
    models = ctx.rows(f"SELECT DISTINCT model FROM {GOLD}.fct_recalled_model WHERE recall_id = '24V935000' ORDER BY 1")
    assert ("MODEL 3",) in models and ("MODEL Y",) in models
    ((units, kind, year),) = ctx.rows(f"SELECT units, kind, year FROM {GOLD}.fct_recall WHERE recall_id = '00T005000'")
    assert (units, kind, year) == (14_400_000, "tire", 2000)
    assert ctx.rows(f"SELECT is_whole FROM {GOLD}.fct_recall_year WHERE year = 2026 AND kind = 'vehicle'") == [(False,)]


def test_only_files_that_changed_are_loaded_again(run):
    first = run()
    assert len(run.site.sent) == 6 and first.out[0].rows_out > 0
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed" and not run.site.sent
    late = path(2024)
    run.site.files[late] = changed(2024, "accident.csv", lambda b: b)
    run.site.changed[late] = "Thu, 02 Apr 2026 19:46:56 GMT"
    ctx = run()
    assert run.site.sent == [late]
    assert ctx.rows(f"SELECT * FROM {GOLD}.fct_year ORDER BY 1") == first.rows(
        f"SELECT * FROM {GOLD}.fct_year ORDER BY 1"
    )


def test_a_year_that_is_not_published_is_no_error_and_a_gap_is(run):
    del run.site.files[path(2024)]
    assert max(run(dt.date(2026, 3, 1)).rows(f"SELECT year FROM {GOLD}.fct_year")) == (2023,)
    del run.site.files[path(2022)]
    with pytest.raises(source.SourceError, match="FARS2022"):
        mod.ingest(Ctx(run.catalog), httpx.MockTransport(run.site), wait_s=0, today=TODAY)


def test_a_file_that_lacks_deaths_stops_the_run_and_gold_stays(run):
    run()
    before = Ctx(run.catalog).rows(f"SELECT * FROM {GOLD}.fct_year ORDER BY 1")
    silver = Ctx(run.catalog).rows("SELECT count(*) FROM lakehouse.slv_roads.crashes")
    run.site.files[path(2023)] = changed(2023, "person.csv", lambda b: b"\n".join(b.split(b"\n")[:40]) + b"\n")
    run.site.changed[path(2023)] = "Thu, 02 Apr 2026 19:46:56 GMT"
    ctx = Ctx(run.catalog)
    mod.ingest(ctx, httpx.MockTransport(run.site), wait_s=0, today=TODAY)
    with pytest.raises(DataQualityError, match=r"\[2023\]"):
        mod.refine(ctx)
    assert Ctx(run.catalog).rows(f"SELECT * FROM {GOLD}.fct_year ORDER BY 1") == before
    assert Ctx(run.catalog).rows("SELECT count(*) FROM lakehouse.slv_roads.crashes") == silver


def test_a_run_that_stopped_within_a_year_loads_that_year_again(run, monkeypatch):
    real = mod._store

    def breaks(ctx, ident, part, *rest):
        if (ident, part) == (mod.RAW["crashes"], "2022"):
            raise RuntimeError("the machine stopped")
        real(ctx, ident, part, *rest)

    monkeypatch.setattr(mod, "_store", breaks)
    with pytest.raises(RuntimeError):
        mod.ingest(Ctx(run.catalog), httpx.MockTransport(run.site), wait_s=0, today=TODAY)
    monkeypatch.setattr(mod, "_store", real)
    run.site.sent.clear()
    ctx = run()
    assert path(2021) not in run.site.sent and path(2022) in run.site.sent
    assert len(ctx.rows(f"SELECT year FROM {GOLD}.fct_year")) == 4


@pytest.mark.parametrize(
    ("file", "edit"),
    [
        ("accident.csv", lambda b: b.replace(b"FATALS", b"KILLED").replace(b"fatals", b"killed")),
        ("person.csv", lambda b: b"<html>closed</html>"),
    ],
)
def test_a_file_with_another_format_is_named(file, edit):
    site = Site()
    site.files[path(2023)] = changed(2023, file, edit)
    with (
        source.client(httpx.MockTransport(site)) as http,
        pytest.raises(source.SourceError, match=r"FARS2023.*another format"),
    ):
        source.crashes(http, "http://x", 2023, wait_s=0)


def test_recalls_with_another_layout_are_refused():
    site, name = Site(), source.RECALL_FILES["until 2009"]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("FLAT_RCL_PRE_2010.txt", "1\t2\t3\r\n")
    site.files[name] = out.getvalue()
    with source.client(httpx.MockTransport(site)) as http, pytest.raises(source.SourceError, match="number of columns"):
        source.recalls(http, "http://x", "until 2009", wait_s=0)


@pytest.mark.parametrize("first", [1974, 2026, 3000])
def test_a_wrong_first_year_is_refused(first):
    with pytest.raises(ValueError, match="first_year"):
        mod.first_year({"first_year": first}, TODAY)
    assert mod.first_year({}, TODAY) == 1975
