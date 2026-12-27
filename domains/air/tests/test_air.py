"""The air pipeline on real rows: Delaware, the District of Columbia, Vermont and Wyoming since 2020, and some days of
stations in Mexico, as the source has them. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
import statistics
import zipfile
from collections import Counter
from pathlib import Path

import duckdb
import httpx
import pyarrow as pa
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_air import pipeline as mod
from openlakehouse_air import source
from openlakehouse_air import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_air.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name.removeprefix("airdata/"): z.read(name) for name in z.namelist()}
GOLD, TODAY = "lakehouse.gld_air", dt.date(2026, 12, 27)
CHANGED, LATER = "Mon, 13 Jul 2026 15:47:44 GMT", "Mon, 14 Dec 2026 15:47:44 GMT"
MEXICO = "80"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, {"first_year": 2020} | params, f"r{id(self)}"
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
    with zipfile.ZipFile(io.BytesIO(FILES[f"{name}.zip"])) as z:
        return list(csv.DictReader(io.StringIO(z.read(f"{name}.csv").decode())))


def changed(name: str, edit) -> bytes:
    """The ZIP file with other text in it."""
    out = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(FILES[f"{name}.zip"])) as old, zipfile.ZipFile(out, "w") as new:
        new.writestr(f"{name}.csv", edit(old.read(f"{name}.csv")))
    return out.getvalue()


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
        self.files[f"{name}.zip"], self.changed[f"{name}.zip"] = changed(name, edit), LATER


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


def test_days_and_years_have_the_figures_of_the_source(run):
    ctx = run()
    theirs = [r for y in range(2020, 2027) for r in table(f"daily_aqi_by_county_{y}") if r["State Code"] != MEXICO]
    ((rows, total),) = ctx.rows(f"SELECT count(*), sum(aqi) FROM {GOLD}.fct_county_day")
    assert (rows, total) == (len(theirs), sum(int(r["AQI"]) for r in theirs))
    some = [r for r in theirs if (r["State Code"], r["County Code"], r["Date"][:4]) == ("56", "013", "2024")]
    ((days, good, bad, ozone, highest, middle, whole),) = ctx.rows(
        "SELECT days, good_days, unhealthy_days, unhealthy_ozone_days, highest_aqi, median_aqi, is_whole "
        f"FROM {GOLD}.fct_county_year WHERE county_code = '56013' AND year = 2024"
    )
    index = [int(r["AQI"]) for r in some]
    assert (days, good, bad) == (len(some), sum(r["Category"] == "Good" for r in some), sum(i > 100 for i in index))
    assert ozone == sum(int(r["AQI"]) > 100 and r["Defining Parameter"] == "Ozone" for r in some)
    assert (highest, middle, whole) == (max(index), statistics.median(index), True)
    states = dict(ctx.rows(f"SELECT state_code, sum(days) FROM {GOLD}.fct_state_year GROUP BY 1"))
    names = Counter(r["State Name"] for r in theirs)
    assert states == {
        "DE": names["Delaware"],
        "DC": names["District Of Columbia"],
        "VT": names["Vermont"],
        "WY": names["Wyoming"],
    }


def test_a_year_that_is_not_over_says_so(run):
    ctx = run()
    assert ctx.rows(f"SELECT DISTINCT year, is_whole FROM {GOLD}.fct_state_year WHERE year > 2024 ORDER BY 1") == [
        (2025, True),
        (2026, False),
    ]
    assert ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_trend") == [(2025,)]


def test_every_station_has_a_place_and_mexico_is_left_out(run):
    ctx = run()
    theirs = {f"{r['State Code']}-{r['County Code']}-{r['Site Number']}": r for r in table("aqs_sites")}
    ours = {r[0]: r[1:] for r in ctx.rows(f"SELECT station_id, latitude, county_code FROM {GOLD}.dim_station")}
    assert set(ours) == {k for k in theirs if not k.startswith(MEXICO)} and len(ours) < len(theirs)
    for station, (latitude, county) in ours.items():
        real = float(theirs[station]["Latitude"] or 0)
        assert latitude == (pytest.approx(real, abs=1e-5) if real else None)
        assert county == station[:2] + station[3:6]
    lost = "SELECT count(*) FROM {0}.{1} f ANTI JOIN {0}.dim_station s USING (station_id)"
    for fact in ("fct_county_day", "fct_station_year"):
        assert ctx.rows(lost.format(GOLD, fact)) == [(0,)]
    ((city, setting, first, last, pollutants),) = ctx.rows(
        f"SELECT city, setting, first_year, last_year, pollutants FROM {GOLD}.dim_station "
        "WHERE station_id = '11-001-0043'"
    )
    assert (city, setting, first, last) == ("Washington", "city", 2020, 2026) and "ozone" in pollutants
    names = {f.name for f in ctx.catalog.load_table("brz_air.stations_raw").schema().fields}
    assert not names & {"address", "zip_code"}


def test_a_level_is_the_figure_that_the_limit_is_about(run):
    ctx = run()
    theirs = [r for r in table("annual_conc_by_monitor_2023") if r["State Code"] == "11"]
    figures = {
        "ozone": ("Ozone 8-hour 2015", "4th Max Value", 1000),
        "PM2.5": ("PM25 Annual 2024", "Arithmetic Mean", 1),
        "NO2": ("NO2 1-hour 2010", "98th Percentile", 1),
        "SO2": ("SO2 1-hour 2010", "99th Percentile", 1),
        "CO": ("CO 8-hour 1971", "2nd Max Non Overlapping Value", 1),
    }
    ours = ctx.rows(
        "SELECT station_id, pollutant, level, above_limit, limit_value "
        f"FROM {GOLD}.fct_station_year JOIN {GOLD}.dim_pollutant USING (pollutant) "
        "WHERE year = 2023 AND state_code = 'DC'"
    )
    assert {r[1] for r in ours} >= set(figures)
    for station, pollutant, level, above, limit in ours:
        if pollutant in figures:
            standard, column, times = figures[pollutant]
            possible = [
                round(float(r[column]) * times, 4)
                for r in theirs
                if r["Pollutant Standard"] == standard
                and r["Event Type"] in ("No Events", "Events Included")
                and station.endswith(r["Site Num"])
            ]
            assert level in [pytest.approx(p, abs=1e-3) for p in possible]
            assert above == (level > limit) or abs(level - limit) < 0.05 * limit


def test_days_of_smoke_count_and_a_monitor_is_there_once(run):
    ctx = run()
    twice = {}
    for r in table("annual_conc_by_monitor_2023"):
        if r["Pollutant Standard"] == "PM25 Annual 2024" and r["Event Type"] != "No Events":
            key = (f"{r['State Code']}-{r['County Code']}-{r['Site Num']}", int(r["POC"]), r["Sample Duration"])
            twice.setdefault(key, {})[r["Event Type"]] = float(r["Arithmetic Mean"])
    assert twice
    for (station, poc, duration), means in twice.items():
        assert ctx.rows(
            "SELECT mean FROM lakehouse.slv_air.monitor_years WHERE pollutant = 'PM2.5' AND year = 2023 "
            f"AND station_id = '{station}' AND poc = {poc} AND duration = '{duration}'"
        ) == [(pytest.approx(means["Events Included"], abs=1e-4),)]


def test_a_trend_has_the_same_stations_in_all_years():
    """Station a halves its level, b lacks a year, c is new and dirty: it must not change the trend."""
    levels = {
        "a": dict(zip(range(2020, 2026), (10.0, 9.0, 8.0, 7.0, 6.0, 5.0), strict=True)),
        "b": {2020: 20.0, 2021: 20.0, 2023: 16.0, 2024: 16.0, 2025: 10.0},
        "c": {2024: 90.0, 2025: 90.0},
    }
    rows = [
        {"station_id": s, "pollutant": "PM2.5", "year": y, "level": v, "is_complete": True, "is_whole": True}
        for s, years in levels.items()
        for y, v in years.items()
    ]
    rows += [{**rows[0], "year": 2026, "is_whole": False}, {**rows[0], "station_id": "d", "is_complete": False}]
    con = duckdb.connect()
    con.register("t", pa.Table.from_pylist(rows))
    con.execute("CREATE TABLE station_year AS SELECT * REPLACE (year::INT AS year) FROM t")
    found = con.sql(sql.TREND_SQL.format(station_year="station_year")).fetchall()
    assert [r[:5] for r in found] == [
        ("PM2.5", 2020, year, 2, level)
        for year, level in zip(range(2020, 2026), (15.0, 14.5, 13.0, 11.5, 11.0, 7.5), strict=True)
    ]
    assert (found[0][6], found[-1][6]) == (0.0, -50.0)


def test_only_files_that_changed_are_loaded_again(run):
    first = run()
    assert len(run.site.sent) == len(FILES) and first.out[0].rows_out > 0
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed" and not run.site.sent
    run.site.put("daily_aqi_by_county_2025", lambda b: b)
    ctx = run()
    assert run.site.sent == ["daily_aqi_by_county_2025.zip"]
    query = f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2"
    assert ctx.rows(query) == first.rows(query)


def test_a_year_that_is_not_published_is_no_error_and_a_gap_is(run):
    for kind in ("daily_aqi_by_county", "annual_conc_by_monitor"):
        del run.site.files[f"{kind}_2026.zip"]
    assert run().rows(f"SELECT max(year) FROM {GOLD}.fct_county_year") == [(2025,)]
    del run.site.files["daily_aqi_by_county_2022.zip"]
    with pytest.raises(source.SourceError, match="daily_aqi_by_county_2022"):
        mod.ingest(Ctx(run.catalog), httpx.MockTransport(run.site), wait_s=0, today=TODAY)


@pytest.mark.parametrize(
    ("name", "edit", "says"),
    [
        ("daily_aqi_by_county_2024", lambda b: b.replace(b'"Good"', b'"Fine"'), "does not fit"),
        ("aqs_sites", lambda b: b.replace(b'"11","001","0043"', b'"11","001","9999"'), "not in the file of stations"),
    ],
)
def test_a_file_that_does_not_fit_stops_the_run_and_gold_stays(run, name, edit, says):
    before = run().rows(f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2")
    silver = Ctx(run.catalog).rows("SELECT count(*), max(_batch_id) FROM lakehouse.slv_air.county_days")
    run.site.put(name, edit)
    ctx = Ctx(run.catalog)
    mod.ingest(ctx, httpx.MockTransport(run.site), wait_s=0, today=TODAY)
    with pytest.raises(DataQualityError, match=says):
        mod.refine(ctx)
    assert Ctx(run.catalog).rows("SELECT count(*), max(_batch_id) FROM lakehouse.slv_air.county_days") == silver
    assert Ctx(run.catalog).rows(f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2") == before


@pytest.mark.parametrize("edit", [lambda b: b.replace(b'"AQI"', b'"Index"'), lambda b: b"<html>closed</html>"])
def test_a_file_with_another_format_is_named(edit):
    site = Site()
    site.put("daily_aqi_by_county_2023", edit)
    with (
        source.client(httpx.MockTransport(site)) as http,
        pytest.raises(source.SourceError, match=r"daily_aqi_by_county_2023.*another format"),
    ):
        source.load(http, "http://x", "days", 2023, wait_s=0)


def test_a_limit_that_the_source_renamed_is_noticed():
    site = Site()
    site.put(
        "annual_conc_by_monitor_2023", lambda b: re.sub(rb'"(Ozone|PM25|PM10|NO2|SO2|CO|Lead) [^"]*"', b'"new"', b)
    )
    with source.client(httpx.MockTransport(site)) as http, pytest.raises(source.SourceError, match="no rows"):
        source.load(http, "http://x", "monitors", 2023, wait_s=0)


@pytest.mark.parametrize("first", [1979, 2026, 3000])
def test_a_wrong_first_year_is_refused(first):
    with pytest.raises(ValueError, match="first_year"):
        mod.first_year({"first_year": first}, TODAY)
    assert mod.first_year({}, TODAY) == 1980
