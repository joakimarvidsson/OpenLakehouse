"""The pipeline of storms and earthquakes on real rows of NOAA and the USGS that were recorded once (public domain)."""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pyarrow as pa
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_hazards import pipeline as mod
from openlakehouse_hazards import source
from openlakehouse_hazards.places import county_name, place_of
from openlakehouse_hazards.transforms import YEAR_SQL
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/noaa_usgs_hazards.zip"
GOLD = "lakehouse.gld_hazards"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "hazards_medallion"

    def __init__(self, catalog, start_year=2025):
        self.catalog, self.params, self.run_id = catalog, {"start_year": start_year}, f"r{id(self)}"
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
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


@pytest.fixture
def run(tmp_path, monkeypatch):
    with zipfile.ZipFile(FIXTURE) as z:
        known = {name: z.read(name).decode() for name in z.namelist()}
    asked = []

    def answer(request):
        name = request.url.path.rsplit("/", 1)[1]
        if name == "query":
            year = request.url.params["starttime"][:4]
            asked.append(year)
            return httpx.Response(200, text=known.get(f"{year}.csv", known["2025.csv"].split("\n")[0]))
        if not name:
            return httpx.Response(200, text=known["index.html"])
        asked.append(name)
        return httpx.Response(200, content=gzip.compress(known[name.removesuffix(".gz")].encode()))

    monkeypatch.setattr(get_settings(), "storms_url", "https://noaa.test/files")
    monkeypatch.setattr(get_settings(), "earthquakes_url", "https://usgs.test/event")
    monkeypatch.setattr(source, "client", lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go():
        ctx = Ctx(cat)
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    go.known, go.asked = known, asked
    return go


def storms_of(known, year):
    """The rows of NOAA, read without the code under test."""
    return list(csv.DictReader(io.StringIO(next(v for k, v in known.items() if f"_d{year}_" in k))))


def test_months_have_every_storm_and_its_harm(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    rows = [*storms_of(run.known, 2025), *storms_of(run.known, 2026)]
    ((storms, deaths, injuries),) = ctx.rows(
        f"SELECT sum(storms)::BIGINT, sum(deaths)::BIGINT, sum(injuries)::BIGINT FROM {GOLD}.fct_storm_month"
    )
    assert storms == len(rows) > 8000
    assert deaths == sum(int(r["DEATHS_DIRECT"]) for r in rows)
    assert injuries == sum(int(r["INJURIES_DIRECT"]) for r in rows)
    hail = [r for r in rows if r["EVENT_TYPE"] == "Hail" and r["STATE"] == "TEXAS"]
    ((n, largest),) = ctx.rows(
        f"SELECT sum(storms)::BIGINT, max(largest_hail_inches) FROM {GOLD}.fct_storm_month "
        "WHERE kind = 'Hail' AND state_code = 'TX'"
    )
    assert (n, largest) == (len(hail), max(float(r["MAGNITUDE"]) for r in hail))


def test_the_flood_in_kerr_county_and_the_fires_in_los_angeles(run):
    """Both killed many people. NOAA has an estimate of the damage for the flood only, and zero is not an estimate."""
    ctx = run()
    q = (
        "SELECT d.place, d.region, max(s.deaths), max(s.damage_usd) "
        f"FROM {GOLD}.fct_severe_storm s JOIN {GOLD}.dim_place d USING (place_code) "
        "WHERE s.day = DATE '{}' AND s.kind = '{}' AND s.state_code = '{}' GROUP BY ALL ORDER BY 3 DESC LIMIT 1"
    )
    assert ctx.rows(q.format("2025-07-04", "Flood", "TX")) == [("Kerr, Texas", "South", 61, 200e6)]
    assert ctx.rows(q.format("2025-01-07", "Wildfire", "CA")) == [("California", "West", 17, None)]


def test_places_are_counties_states_seas_and_countries(run):
    ctx = run()
    kinds = dict(ctx.rows(f"SELECT kind, count(*) FROM {GOLD}.dim_place GROUP BY 1"))
    assert kinds["county"] > 1500 and kinds["state"] == 51 and kinds["sea area"] == 15 and kinds["country"] > 150
    ((name, state, country, lat),) = ctx.rows(
        f"SELECT place, state_code, country_code, latitude FROM {GOLD}.dim_place WHERE place_code = '48201'"
    )
    assert (name, state, country) == ("Harris, Texas", "TX", "USA") and 29 < lat < 31
    # A country has one name, and US territories are not there twice.
    names = dict(ctx.rows(f"SELECT place_code, place FROM {GOLD}.dim_place WHERE kind IN ('country', 'territory')"))
    assert (names["MMR"], names["MEX"], names["PR"]) == ("Myanmar", "Mexico", "Puerto Rico") and "PRI" not in names


def test_earthquakes_have_their_country(run):
    ctx = run()
    ((day, magnitude, place),) = ctx.rows(
        f"SELECT e.day, e.magnitude, d.place FROM {GOLD}.fct_earthquake e JOIN {GOLD}.dim_place d USING (place_code) "
        "ORDER BY e.magnitude DESC LIMIT 1"
    )
    assert (day, magnitude, place) == (dt.date(2025, 7, 29), 8.8, "Russia")
    delivered = [r for y in (2025, 2026) for r in csv.DictReader(io.StringIO(run.known[f"{y}.csv"]))]
    quakes = [r for r in delivered if r["type"] == "earthquake" and float(r["mag"]) >= 4.5]
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_earthquake") == [(len(quakes),)]


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("190 km SSE of Baubau, Indonesia", "IDN"),
        ("12 km NNE of Cayucos, California", "CA"),
        ("5 km W of Cobb, CA", "CA"),
        ("30 km S of Tbilisi, Georgia", "GEO"),
        ("Izu Islands, Japan region", "JPN"),
        ("2010 Maule, Chile Earthquake", "CHL"),
        ("2004 Great Sumatra-Andaman Islands Earthquake", "IDN"),
        ("near the coast of central Peru", "PER"),
        ("off the coast of Oregon", "OR"),
        ("Pazarcik earthquake, Kahramanmaras earthquake sequence", "TUR"),
        ("28 km SE of Guánica, Puerto Rico", "PR"),
        ("Kermadec Islands region", "OCEAN"),
        ("south of the Fiji Islands", "OCEAN"),
        ("east of the Kuril Islands", "OCEAN"),
    ],
)
def test_the_country_is_in_the_name_of_the_place(text, code):
    assert place_of(text) == code


def test_names_of_counties():
    names = ["ST. MARY'S", "MCLEAN", "NORFOLK (C)", "PRINCE GEORGE'S", "O'BRIEN", "DE KALB"]
    assert [county_name(n) for n in names] == [
        "St. Mary's",
        "McLean",
        "Norfolk",
        "Prince George's",
        "O'Brien",
        "De Kalb",
    ]


def test_twelve_months_are_empty_until_all_are_there():
    con = duckdb.connect()
    months = [dt.date(2025, m, 28) for m in range(1, 13)] + [dt.date(2026, 1, 28)]
    ends = con.execute("SELECT list(last_day(d) ORDER BY d) FROM unnest(?) t(d)", [months]).fetchall()[0][0]
    con.register(
        "storm_month",
        pa.table({"month_end": ends, "deaths": [1] * 13, "damage_usd": [2.0] * 13, "storms": [3] * 13}).append_column(
            "kind", pa.array(["Tornado"] * 13)
        ),
    )
    con.register("quake", pa.table({"day": [dt.date(2025, 6, 1), dt.date(2026, 2, 2)], "magnitude": [6.0, 5.9]}))
    rows = con.sql(
        YEAR_SQL, params={"first": ends[0], "last": dt.date(2026, 2, 28), "storms_until": ends[-1]}
    ).to_arrow_table()
    found = {str(r["month_end"]): tuple(r.values())[1:] for r in rows.to_pylist()}
    assert found["2025-11-30"] == (None, None, None, None)
    assert found["2025-12-31"] == found["2026-01-31"] == (12, 24.0, 36, 1)
    assert found["2026-02-28"] == (None, None, None, 1)  # storms are not published yet


def test_only_new_files_are_fetched_again(run):
    q = f"SELECT count(*), sum(damage_usd::DECIMAL(38, 2)), sum(deaths) FROM {GOLD}.fct_storm_month"
    before = run().rows(q)
    assert sum("Storm" in a for a in run.asked) == 2
    run.asked.clear()
    assert run().rows(q) == before
    assert not [a for a in run.asked if "Storm" in a] and str(dt.datetime.now(dt.UTC).year) in run.asked
    # NOAA has corrected 2026: one storm is gone, and the file has a new name.
    old = next(k for k in run.known if "_d2026_" in k)
    new = re.sub(r"_c\d+", "_c20991231", old)
    run.known[new] = "\n".join(run.known[old].rstrip().split("\n")[:-1])
    run.known["index.html"] += f'\n<a href="{new}.gz">'
    run.asked.clear()
    assert run().rows(q)[0][0] <= before[0][0] and [a for a in run.asked if "Storm" in a] == [f"{new}.gz"]


def test_a_missing_part_stops_the_run(run):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_storm_month")
    old = next(k for k in run.known if "_d2026_" in k)
    new = re.sub(r"_c\d+", "_c20991231", old)
    run.known["index.html"] += f'\n<a href="{new}.gz">'
    run.known[new] = "\n".join(run.known[old].split("\n")[:3])
    with pytest.raises(DataQualityError, match=r"the storms of 2026 are from \d states only"):
        run()
    run.known[new] = "a,b\n1,2\n"
    with pytest.raises(source.SourceError, match="does not know, without EVENT_ID"):
        run()
    run.known["index.html"] = "nothing here"
    with pytest.raises(source.SourceError, match="the list of files"):
        run()
    run.known["index.html"] = "".join(f"StormEvents_details-ftp_v1.0_d{y}_c20260101.csv.gz " for y in (2025, 2027))
    with pytest.raises(DataQualityError, match="no file of storms for 2026"):
        run()
    assert before[0][0] > 1000


def test_years_that_make_no_sense_are_refused():
    mod.check({"start_year": 1996})
    for year in (1995, dt.datetime.now(dt.UTC).year):
        with pytest.raises(ValueError, match="start_year"):
            mod.check({"start_year": year})
