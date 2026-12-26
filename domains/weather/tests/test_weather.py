"""The weather pipeline on real measurements of five stations, recorded from NOAA
(``infra/compose/fixtures/noaa_daily.csv``), and the rules on values that were changed by hand."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from collections import Counter
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.pipelines.execution import discover_pipelines
from openlakehouse.pipelines.us_states import STATES
from openlakehouse_weather import pipeline as mod
from openlakehouse_weather import source
from openlakehouse_weather.places import CITIES
from pyiceberg.catalog.sql import SqlCatalog

RECORDED = (Path(__file__).parents[3] / "infra/compose/fixtures/noaa_daily.csv").read_text()
STATIONS = "USW00003017,USW00003940,USW00012839,USW00023174,USW00094728"
PARAMS = {"days": 32, "start_date": None, "end_date": "2026-02-15", "stations": STATIONS}


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "weather_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges = {}, []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.execute(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


def served(text, asked=None):
    """The service, answering with the recorded rows that a request is for."""

    def answer(request):
        q = request.url.params
        if asked is not None:
            asked.append(q)
        rows = list(csv.reader(io.StringIO(text)))
        out = io.StringIO()
        csv.writer(out, quoting=csv.QUOTE_ALL).writerows(
            [rows[0]]
            + [
                r
                for r in rows[1:]
                if (r[0] in q["stations"] or r[0] not in STATIONS) and q["startDate"] <= r[5] <= q["endDate"]
            ]
        )
        return httpx.Response(200, text=out.getvalue())

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    real = source.fetch

    def go(text=RECORDED, **params):
        monkeypatch.setattr(source, "fetch", lambda *a: real(*a, transport=served(text), wait_s=0))
        ctx = Ctx(cat, {**PARAMS, **params})
        ctx.out = [s.fn(ctx) for s in mod.pipeline.steps]
        ctx.rows = lambda q: [tuple(r.values()) for r in ctx.sql(q).to_pylist()]
        return ctx

    go.catalog = cat
    return go


def test_every_fact_has_its_location(run):
    ctx = run()
    assert ctx.rows(
        "SELECT city, state, region, round(latitude, 1), elevation_m, days "
        "FROM lakehouse.gld_weather.dim_location ORDER BY city"
    ) == [
        ("Denver", "Colorado", "West", 39.8, 1647.2, 32),
        ("Jackson", "Mississippi", "South", 32.3, 90.2, 32),
        ("Los Angeles", "California", "West", 33.9, 29.7, 32),
        ("Miami", "Florida", "South", 25.8, 1.4, 32),
        ("New York", "New York", "Northeast", 40.8, 42.7, 32),
    ]
    joined = "lakehouse.gld_weather.fct_daily_weather JOIN lakehouse.gld_weather.dim_location USING (location_id)"
    assert ctx.rows(f"SELECT count(*), count(DISTINCT city) FROM {joined}") == [(160, 5)]
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.edges[-1] == ([mod.SILVER, mod.STATIONS], [mod.DIM_LOCATION, mod.WEATHER])


def test_values_are_what_noaa_measured_in_metric_units(run):
    ctx = run()
    raw = {(r["STATION"], r["DATE"]): r for r in csv.DictReader(io.StringIO(RECORDED))}
    rows = ctx.sql("SELECT * FROM lakehouse.gld_weather.fct_daily_weather").to_pylist()
    for row in rows:
        r = raw[row["location_id"], str(row["observed_on"])]
        for column, name, unit in (
            ("tmax_c", "TMAX", 10),
            ("tmin_c", "TMIN", 10),
            ("precipitation_mm", "PRCP", 10),
            ("snow_depth_mm", "SNWD", 1),
            ("wind_avg_ms", "AWND", 10),
        ):
            flagged = r[name] and r[f"{name}_ATTRIBUTES"].split(",")[1]
            want = None if not r[name] or flagged else int(r[name]) / unit
            assert row[column] == want, (row["location_id"], row["observed_on"], column)
        if row["tmean_c"] is not None:
            assert row["heating_degree_days"] - row["cooling_degree_days"] == pytest.approx(18 - row["tmean_c"])
    ny = [r for r in rows if r["location_id"] == "USW00094728"]
    assert ny[5]["tmean_7d_c"] is None  # six days are not a week
    assert ny[6]["tmean_7d_c"] == pytest.approx(sum(r["tmean_c"] for r in ny[:7]) / 7, abs=0.01)


def test_values_that_noaa_doubts_are_set_aside(run):
    got = run().rows("SELECT location_id, observed_on, element, value, reason FROM lakehouse.slv_weather.daily_rejects")
    assert sorted(got) == [
        ("USW00003940", "2026-01-30", "TMIN", "6", "failed a quality check of NOAA (I)"),
        ("USW00003940", "2026-01-31", "TMAX", "-6", "failed a quality check of NOAA (I)"),
    ]


def _changed(station, date, **values):
    rows = list(csv.DictReader(io.StringIO(RECORDED)))
    for r in rows:
        if (r["STATION"], r["DATE"]) == (station, date):
            r.update(values)
    out = io.StringIO()
    w = csv.DictWriter(out, rows[0].keys(), quoting=csv.QUOTE_ALL)
    w.writeheader()
    w.writerows(rows)
    return out.getvalue()


@pytest.mark.parametrize(
    ("values", "reasons"),
    [
        ({"PRCP": "-9999"}, {"PRCP": "not believable"}),
        ({"TMAX": "999"}, {"TMAX": "not believable"}),
        ({"AWND": "n/a"}, {"AWND": "not a number"}),
        ({"TMAX": "-300", "TMIN": "-100"}, {"TMAX": "minimum above maximum", "TMIN": "minimum above maximum"}),
        ({"STATION": "CA001012550"}, {None: "not a station of the US government"}),
        ({"DATE": "2026-02-0x"}, {None: "not a date"}),
    ],
)
def test_bad_values_do_not_reach_silver(run, values, reasons):
    ctx = run(_changed("USW00094728", "2026-02-10", **values))
    got = ctx.rows("SELECT element, reason FROM lakehouse.slv_weather.daily_rejects WHERE location_id <> 'USW00003940'")
    assert dict(got) == reasons
    n = ctx.rows("SELECT count(*) FROM lakehouse.gld_weather.fct_daily_weather")[0][0]
    assert n == (159 if None in reasons else 160)


def test_loading_days_again_takes_corrections_and_keeps_the_rest(run):
    run()
    before = run.catalog.load_table(mod.WEATHER).scan().to_arrow().num_rows
    text = _changed("USW00094728", "2026-02-10", TMAX="123")
    ctx = run(text, days=10, stations="USW00094728")
    day = "location_id = 'USW00094728' AND observed_on = DATE '2026-02-10'"
    assert ctx.rows(f"SELECT tmax_c FROM lakehouse.gld_weather.fct_daily_weather WHERE {day}") == [(12.3,)]
    assert ctx.rows("SELECT count(*), count(DISTINCT location_id) FROM lakehouse.gld_weather.fct_daily_weather") == [
        (before, 5)
    ]
    assert ctx.out[1].rows_in == 10  # only what is new in Bronze
    assert ctx.rows("SELECT count(*) FROM lakehouse.gld_weather.dim_location") == [(5,)]


def test_a_source_that_changed_stops_the_run_and_leaves_gold(run):
    run()
    before = run.catalog.load_table(mod.WEATHER).current_snapshot().snapshot_id
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(RECORDED.replace('",,1"', '",X,1"'))  # NOAA doubts nearly everything
    with pytest.raises(DataQualityError, match="no data"):
        run(end_date="2020-01-31")
    assert run.catalog.load_table(mod.WEATHER).current_snapshot().snapshot_id == before


def test_requests_are_split_and_say_what_is_needed():
    asked = []
    ids = list(CITIES)
    parts = list(
        source.fetch("http://x", ids, dt.date(2025, 12, 1), dt.date(2026, 1, 31), served(RECORDED, asked), wait_s=0)
    )
    assert len(asked) == len(parts) == 12  # two years of six groups of stations
    assert {q["startDate"] for q in asked} == {"2025-12-01", "2026-01-01"}
    assert sorted(s for q in asked[:6] for s in q["stations"].split(",")) == ids
    assert Counter(r["station"] for p in parts for r in p) == dict.fromkeys(STATIONS.split(","), 17)


def test_the_service_is_asked_again_only_when_that_can_help():
    calls = []

    def answer(status, then=200):
        def f(request):
            calls.append(1)
            return httpx.Response(status if len(calls) < 3 else then, text=RECORDED)

        return httpx.MockTransport(f)

    day = dt.date(2026, 1, 15)
    assert len(next(source.fetch("http://x", ["a"], day, day, answer(503), wait_s=0))) == 160 and len(calls) == 3
    calls.clear()
    with pytest.raises(source.SourceError, match="HTTP 400"):
        next(source.fetch("http://x", ["a"], day, day, answer(400), wait_s=0))
    assert len(calls) == 1
    with pytest.raises(source.SourceError, match="HTTP 500"):
        next(source.fetch("http://x", ["a"], day, day, answer(500, 500), wait_s=0))
    with pytest.raises(source.SourceError, match="without the columns NAME"):
        source.parse('"STATION","DATE"\n"USW00094728","2026-01-01"\n')
    assert source.parse('"STATION","DATE","ACMC"\n') == []  # no data at all


def test_parameters():
    p = discover_pipelines()["weather_medallion"]
    today = dt.date(2026, 12, 26)
    d = p.resolve_params({})
    assert mod.period(d, today) == (dt.date(2025, 12, 27), today) and mod.stations(d) == list(CITIES)
    assert mod.period({**d, "start_date": "2026-12-01"}, today) == (dt.date(2026, 12, 1), today)
    assert p.resolve_params({"end_date": "", "start_date": ""})
    for bad in (
        {"stations": "CA001012550"},
        {"stations": "US1NYNY0074"},
        {"days": 0},
        {"start_date": "2026-02-01", "end_date": "2026-01-01"},
        {"start_date": "1800-01-01"},
        {"end_date": "soon"},
    ):
        with pytest.raises(ValueError):
            p.resolve_params(bad)


def test_the_default_stations_cover_every_state():
    assert len(CITIES) == 52 and all(source.STATION.fullmatch(s) for s in CITIES)
    assert len(STATES) == 51 and {r for _, r, _ in STATES.values()} == {"Northeast", "Midwest", "South", "West"}
    assert get_settings().weather_url.startswith("https://www.ncei.noaa.gov/")
