"""The flights pipeline on real flights of September and October 2026: the first week of each month, from and to five
airports, values unchanged. ``live.py`` asks the source itself."""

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
from openlakehouse_flights import pipeline as mod
from openlakehouse_flights import source
from openlakehouse_flights.source import SourceError
from openlakehouse_flights.transforms import DIM_AIRPORT_SQL
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_flights.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
MONTH = "PREZIP/On_Time_Reporting_Carrier_On_Time_Performance_1987_present_2026_{}.zip"
GOLD = "lakehouse.gld_flights"
CHANGED = "Wed, 16 Dec 2026 21:46:18 GMT"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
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


def unpacked(month: int) -> list[dict[str, str]]:
    """The flights of a month, read without the code under test."""
    with zipfile.ZipFile(io.BytesIO(FILES[MONTH.format(month)])) as z:
        (name,) = [n for n in z.namelist() if n.endswith(".csv")]
        return list(csv.DictReader(io.StringIO(z.read(name).decode("latin-1"))))


def packed(rows: list[dict[str, str]]) -> bytes:
    text = io.StringIO()
    out = csv.DictWriter(text, list(rows[0]))
    out.writeheader()
    out.writerows(rows)
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("month.csv", text.getvalue().encode("latin-1"))
    return body.getvalue()


class Site:
    """The two sites. It knows what was asked and answers 304 as the real one does."""

    def __init__(self):
        self.files, self.changed, self.asked, self.sent = dict(FILES), {}, [], []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        file = (
            r.url.path.removeprefix("/").replace("Download_Lookup.asp", "airlines.csv").split("ourairports-data/")[-1]
        )
        self.asked.append(file)
        changed = self.changed.get(file, CHANGED)
        if file not in self.files:
            return httpx.Response(404)
        if r.headers.get("if-modified-since") == changed:
            return httpx.Response(304)
        self.sent.append(file)
        return httpx.Response(200, content=self.files[file], headers={"last-modified": changed})


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    site = Site()

    def go(**params):
        ctx = Ctx(cat, mod.pipeline.resolve_params({"months": 2, "end_month": "2026-10", **params}))
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(site), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog, go.site = cat, site
    return go


def test_every_flight_is_there_as_delivered(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    there = [r for m in (9, 10) for r in unpacked(m)]
    late = [r for r in there if r["ArrDelay"] and float(r["ArrDelay"]) >= 15]
    gone = [r for r in there if r["Cancelled"] == "1.00"]
    assert ctx.rows(
        f"SELECT count(*), count(*) FILTER (is_cancelled), count(*) FILTER (arrival_delay_min >= 15), "
        f"sum(weather_delay_min) FROM {GOLD}.fct_flight"
    ) == [(len(there), len(gone), len(late), sum(float(r["WeatherDelay"]) for r in late))]
    one = next(r for r in late if r["Origin"] == "ANC")
    ((when, hour, delay, km, plane),) = ctx.rows(
        "SELECT scheduled_departure, departure_hour, arrival_delay_min, distance_km, tail_number "
        f"FROM {GOLD}.fct_flight WHERE flight_date = '{one['FlightDate']}' AND origin_code = 'ANC' "
        f"AND airline_code = '{one['Reporting_Airline']}' "
        f"AND flight_number = {one['Flight_Number_Reporting_Airline']}"
    )
    assert when == dt.datetime.strptime(one["FlightDate"] + one["CRSDepTime"], "%Y-%m-%d%H%M")  # noqa: DTZ007 local
    assert hour == when.hour and delay == float(one["ArrDelay"]) and plane == one["Tail_Number"]
    assert km == round(float(one["Distance"]) * 1.609344)
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_flights.rejects") == [(0,)]


def test_on_time_means_the_same_everywhere(run):
    ctx = run()
    there = unpacked(10)
    on_time = [r for r in there if r["ArrDelay"] and float(r["ArrDelay"]) < 15]
    share = round(100 * len(on_time) / len(there), 2)
    assert ctx.rows(f"SELECT flights, on_time, on_time_pct FROM {GOLD}.fct_month WHERE month = '2026-10-01'") == [
        (len(there), len(on_time), pytest.approx(share, abs=0.006))
    ]
    for fact in ("fct_day", "fct_airline_month", "fct_airport_month", "fct_route_month"):
        since = f"{'flight_date' if fact == 'fct_day' else 'month'} >= '2026-10-01'"
        assert ctx.rows(f"SELECT sum(on_time)::INT FROM {GOLD}.{fact} WHERE {since}") == [(len(on_time),)], fact


def test_a_renamed_airport_keeps_its_place():
    """West Palm Beach was PBI until July 2026 and is DJT since then. The list of airports only has the new code."""
    con = duckdb.connect()
    con.register("listed", source.airports(httpx.Client(transport=httpx.MockTransport(_airports)), "http://list", 0))
    con.execute(
        "CREATE TABLE f AS SELECT origin_code, 'West Palm Beach/Palm Beach, FL' AS origin_city, 'FL' AS origin_state,"
        " 'Florida' AS origin_state_name, flight_date, 'BOS' AS destination_code, 'Boston, MA' AS destination_city,"
        " 'MA' AS destination_state, 'Massachusetts' AS destination_state_name"
        " FROM (VALUES ('PBI', DATE '2026-07-31'), ('DJT', DATE '2026-08-01'), ('MFW', DATE '2026-08-01'))"
        " AS v(origin_code, flight_date)"
    )
    con.execute("UPDATE f SET origin_city = 'Magaruque' WHERE origin_code = 'MFW'")  # the same keyword, another town
    query = DIM_AIRPORT_SQL.format(flights="f", airports="listed")
    assert con.sql(f"SELECT airport_code, current_code, round(latitude, 2) FROM ({query})").fetchall() == [
        ("BOS", "BOS", 42.36),
        ("DJT", "DJT", 26.68),
        ("MFW", "MFW", None),
        ("PBI", "DJT", 26.68),
    ]


def _airports(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, content=FILES["airports.csv"])


def test_airports_have_a_place(run):
    ctx = run()
    assert ctx.rows(
        "SELECT airport_code, city, state_code, country_code, round(latitude), round(longitude) "
        f"FROM {GOLD}.dim_airport WHERE airport_code IN ('ANC', 'GUM', 'SJU') ORDER BY 1"
    ) == [
        ("ANC", "Anchorage", "AK", "USA", 61, -150),
        ("GUM", "Guam", "TT", "GUM", 13, 145),
        ("SJU", "San Juan", "PR", "PRI", 18, -66),
    ]
    for key in ("origin_code", "destination_code"):
        assert ctx.rows(
            f"SELECT count(*) FROM {GOLD}.fct_flight ANTI JOIN {GOLD}.dim_airport ON airport_code = {key}"
        ) == [(0,)]
    assert ctx.rows(f"SELECT airline_name FROM {GOLD}.dim_airline WHERE airline_code = 'DL'") == [
        ("Delta Air Lines Inc.",)
    ]


def test_only_months_that_changed_are_loaded_again(run):
    flights = f"SELECT * FROM {GOLD}.fct_flight ORDER BY ALL"
    had = run().rows(flights)
    run.site.sent.clear()
    again = run()
    assert run.site.sent == ["airports.csv", "airlines.csv"] and again.out[0].rows_out == 0
    assert "0 months are new" in again.out[2].message and again.rows(flights) == had

    september = MONTH.format(9)
    run.site.files[september] = packed(unpacked(9)[1:])
    run.site.changed[september] = "Fri, 25 Dec 2026 00:00:00 GMT"
    after = run()
    assert after.out[1].rows_out == len(unpacked(9)) - 1 and len(after.rows(flights)) == len(had) - 1


def test_flights_are_loaded_when_the_names_of_airlines_are_gone(run):
    """The site took its list down on 2026-12-27, while it had the flights."""
    names = f"SELECT airline_code, airline_name FROM {GOLD}.dim_airline ORDER BY 1"
    theirs = run.site.files.pop("airlines.csv")
    first = run()
    alone = first.rows(names)
    assert first.out[0].rows_out > 0 and all(code != name for code, name in alone)
    assert [check for check, passed in first.checks.items() if not passed] == [
        "brz_flights.airlines_raw: the site has the names of airlines"
    ]
    run.site.files["airlines.csv"] = theirs.replace(b"Delta Air Lines Inc.", b"Delta")
    assert dict(run().rows(names)) == {**dict(alone), "DL": "Delta"}
    del run.site.files["airlines.csv"]
    assert dict(run().rows(names))["DL"] == "Delta"  # the last list stays


def test_older_months_stay_and_the_newest_is_found_alone(run, monkeypatch):
    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 27, tzinfo=tz)

    monkeypatch.setattr(mod.dt, "datetime", Clock)
    run(months=1, end_month="2026-09")
    run.site.asked.clear()
    ctx = run(months=1, end_month=None)
    assert [f[-11:-4] for f in run.site.asked[2:]] == ["2026_12", "2026_11", "2026_10"]
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_month") == [(2,)]
    with pytest.raises(SourceError, match="no flights of August 2026"):
        run(months=3)


def test_a_few_bad_rows_are_set_aside_and_many_stop_the_run(run):
    rows, file = unpacked(10), MONTH.format(10)
    rows[0]["FlightDate"], rows[1]["Origin"], rows[2]["CRSDepTime"] = "2026-13-01", "", "99xx"
    run.site.files[file] = packed([*rows, rows[5]])
    ctx = run()
    assert ctx.rows("SELECT reason, count(*) FROM lakehouse.slv_flights.rejects GROUP BY 1 ORDER BY 1") == [
        ("no airport", 1),
        ("not in this month", 1),
        ("there twice", 1),
        ("unreadable time", 1),
    ]
    had = ctx.rows(f"SELECT * FROM {GOLD}.fct_month ORDER BY 1")
    run.site.files[file] = packed([r | {"Distance": ""} for r in rows])
    run.site.changed[file] = "Fri, 25 Dec 2026 00:00:00 GMT"
    with pytest.raises(DataQualityError, match="broke a rule"):
        run()
    assert Ctx(run.catalog, {}).rows(f"SELECT * FROM {GOLD}.fct_month ORDER BY 1") == had


def test_delays_that_do_not_fit_their_causes_leave_gold_alone(run):
    had = run().rows(f"SELECT * FROM {GOLD}.fct_flight ORDER BY ALL")
    file = MONTH.format(10)
    run.site.files[file] = packed([r | {"CarrierDelay": r["CarrierDelay"] and "900"} for r in unpacked(10)])
    run.site.changed[file] = "Fri, 25 Dec 2026 00:00:00 GMT"
    with pytest.raises(DataQualityError, match="do not fit their causes"):
        run()
    assert Ctx(run.catalog, {}).rows(f"SELECT * FROM {GOLD}.fct_flight ORDER BY ALL") == had


def test_another_format_is_said_so(run):
    run.site.files[MONTH.format(10)] = packed([{"a": "1"}])
    with pytest.raises(SourceError, match="another format"):
        run()
    run.site.files[MONTH.format(10)] = b"<html>Sorry</html>"
    with pytest.raises(SourceError, match="cannot be read"):
        run()


@pytest.mark.parametrize("params", [{"months": 0}, {"months": 121}, {"end_month": "October"}, {"end_month": "1980-01"}])
def test_impossible_months_are_refused(params):
    with pytest.raises(ValueError, match="month"):
        mod.check_params(mod.pipeline.resolve_params(params))


def test_every_table_names_its_source():
    assert all("US Bureau of Transportation Statistics" in comment for _, comment in mod.GOLD.values())
