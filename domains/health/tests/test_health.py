"""The health pipeline on real rows of the CDC: Delaware, the District of Columbia, Vermont, Wyoming and a few other
counties, the state and city of New York, and the country. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import io
import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_health import pipeline as mod
from openlakehouse_health import source
from openlakehouse_health import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_health.zip"
with zipfile.ZipFile(FIXTURE) as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD, CHANGED = "lakehouse.gld_health", "Wed, 16 Dec 2026 14:00:00 GMT"
PLACES, OVERDOSES, COUNTIES, RATES = "swc5-untb.csv", "xkb8-kh2a.csv", "gb4e-yj24.csv", "489q-934x.csv"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog):
        self.catalog, self.params, self.run_id = catalog, {}, f"r{id(self)}"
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
    """The rows as the source has them, read without the code of the plugin."""
    return list(csv.DictReader(io.StringIO(FILES[name].decode())))


class Site:
    def __init__(self):
        self.files, self.changed, self.sent = dict(FILES), dict.fromkeys(FILES, CHANGED), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/catalog/v1":
            return httpx.Response(200, content=self.files["catalog.json"])
        name = request.url.path.removeprefix("/resource/")
        if name not in self.files:
            return httpx.Response(404)
        assert request.url.params["$limit"] == "5000000" and request.url.params["$order"] == ":id"
        if request.headers.get("if-modified-since") == self.changed[name]:
            return httpx.Response(304)
        self.sent.append(name)
        return httpx.Response(200, content=self.files[name], headers={"last-modified": self.changed[name]})


@pytest.fixture
def site():
    return Site()


@pytest.fixture
def run(tmp_path, site):
    catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go() -> Ctx:
        ctx = Ctx(catalog)
        ctx.loaded = mod.ingest(ctx, httpx.MockTransport(site), 0)
        mod.refine(ctx)
        ctx.out = mod.build_gold(ctx)
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    return go


def test_a_measure_of_a_county_is_the_one_of_the_source(run):
    ctx = run()
    said = {
        r["datavaluetypeid"]: r
        for r in table(PLACES)
        if (r["locationid"], r["measureid"]) == ("48453", "CSMOKING")  # Travis, Texas
    }
    ((pct, low, high, crude, year),) = ctx.rows(
        f"SELECT pct, low_pct, high_pct, crude_pct, year FROM {GOLD}.fct_county_measure "
        "WHERE county_code = '48453' AND measure = 'smoking'"
    )
    by_age = said["AgeAdjPrv"]
    assert [pct, low, high, crude] == [
        float(v)
        for v in (
            by_age["data_value"],
            by_age["low_confidence_limit"],
            by_age["high_confidence_limit"],
            said["CrdPrv"]["data_value"],
        )
    ]
    assert year == int(by_age["year"])
    for fact in ("fct_county_measure", "fct_county_overdose_month"):
        other = f"JOIN {GOLD}.dim_county d USING (county_code) WHERE f.place <> d.place"
        assert ctx.rows(f"SELECT DISTINCT f.place, d.place FROM {GOLD}.{fact} f {other}") == []
    ((place, latitude, longitude, people),) = ctx.rows(
        f"SELECT place, latitude, longitude, population FROM {GOLD}.dim_county WHERE county_code = '48453'"
    )
    assert place == "Travis, Texas" and (round(latitude, 1), round(longitude, 1)) == (30.3, -97.8)
    assert people == int(by_age["totalpopulation"].replace(",", ""))


def test_every_measure_has_a_name_that_says_what_it_is(run):
    ctx = run()
    rows = ctx.rows(f"SELECT measure, title, better, share_of, usa_pct FROM {GOLD}.dim_measure ORDER BY 1")
    assert len(rows) == 40 and {r[0] for r in rows} == {name for name, _ in sql.MEASURES.values()}
    by_name = {r[0]: r[1:] for r in rows}
    assert by_name["uninsured"][:3] == ("No health insurance", "low", "adults aged 18 to 64")
    assert by_name["mammography"][1:3] == ("high", "women aged 50 to 74") and by_name["food_stamps"][1] is None
    usa = {r["measureid"]: r for r in table(PLACES) if r["stateabbr"] == "US" and r["datavaluetypeid"] == "AgeAdjPrv"}
    assert by_name["diabetes"][3] == float(usa["DIABETES"]["data_value"])
    # The country is no county.
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_county WHERE state_code = 'US' OR county_code = '00059'") == [
        (0,)
    ]


def test_a_measure_that_is_new_keeps_its_name(run, site):
    site.files[PLACES] = (
        FILES[PLACES].replace(b'"CSMOKING"', b'"VAPING"').replace(b'"Current Cigarette Smoking"', b'"E-cigarettes"')
    )
    assert run().rows(f"SELECT title, better FROM {GOLD}.dim_measure WHERE measure = 'vaping'") == [
        ("E-cigarettes", "low")
    ]


def test_a_state_is_the_mean_of_its_counties_by_adults(run):
    ctx = run()
    rows = [
        (float(r["data_value"]), int(r["totalpop18plus"].replace(",", "")))
        for r in table(PLACES)
        if (r["stateabbr"], r["measureid"], r["datavaluetypeid"]) == ("VT", "OBESITY", "AgeAdjPrv")
    ]
    mean = sum(share * adults for share, adults in rows) / sum(adults for _, adults in rows)
    ((pct, counties),) = ctx.rows(
        f"SELECT pct, counties FROM {GOLD}.fct_state_measure WHERE state_code = 'VT' AND measure = 'obesity'"
    )
    assert pct == pytest.approx(mean) and counties == len(rows) == 14


def test_overdoses_of_the_country_have_the_estimate_and_the_change(run):
    ctx = run()
    said = {
        (r["year"], r["month"]): r
        for r in table(OVERDOSES)
        if (r["state"], r["indicator"]) == ("US", "Number of Drug Overdose Deaths")
    }
    now, before = (int(said[year, "July"]["predicted_value"]) for year in ("2026", "2025"))
    rows = ctx.rows(
        "SELECT deaths, reported_deaths, deaths_year_before, change_pct, pct_of_all "
        f"FROM {GOLD}.fct_usa_overdose_month WHERE drug = 'any' AND month_end = DATE '2026-07-31'"
    )
    assert rows == [
        (now, int(said["2026", "July"]["data_value"]), before, round(100 * (now - before) / before, 1), 100.0)
    ]
    assert ctx.out.message.endswith(f"{now} deaths from overdoses in the 12 months to July 2026")


def test_new_york_has_its_city_in_it(run):
    ctx = run()
    said = {
        r["state"]: int(r["predicted_value"])
        for r in table(OVERDOSES)
        if (r["year"], r["month"], r["indicator"]) == ("2026", "July", "Number of Drug Overdose Deaths")
    }
    assert ctx.rows(
        f"SELECT deaths FROM {GOLD}.fct_state_overdose_month "
        "WHERE state_code = 'NY' AND drug = 'any' AND month_end = DATE '2026-07-31'"
    ) == [(said["NY"] + said["YC"],)]
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_state_overdose_month WHERE state_code IN ('YC', 'US')") == [(0,)]


def test_a_drug_that_the_source_keeps_back_is_not_there(run):
    ctx = run()
    kept_back = [
        r
        for r in table(OVERDOSES)
        if r["state"] == "WY" and (r["year"], r["month"]) == ("2026", "July") and not r["data_value"]
    ]
    assert kept_back
    ours = {theirs: name for name, (theirs, _, _) in sql.DRUGS.items()}
    month = "state_code = 'WY' AND month_end = DATE '2026-07-31'"
    there = {d for (d,) in ctx.rows(f"SELECT drug FROM {GOLD}.fct_state_overdose_month WHERE {month}")}
    assert not there & {ours.get(r["indicator"]) for r in kept_back} and "any" in there


def test_small_numbers_of_a_county_are_marked_and_not_guessed(run):
    ctx = run()
    rows = ctx.rows(f"SELECT deaths, is_1_to_9 FROM {GOLD}.fct_county_overdose_month")
    assert any(small for _, small in rows) and any(deaths == 0 for deaths, _ in rows)
    assert all((deaths is None) == small for deaths, small in rows)


def test_a_city_that_became_a_part_of_its_county_is_not_counted_twice(run):
    ctx = run()
    twice = [r for r in table(COUNTIES) if r["fips"] == "51019" and (r["year"], r["month"]) == ("2025", "3")]
    assert len(twice) == 2
    assert ctx.rows(
        f"SELECT d.county, f.deaths FROM {GOLD}.fct_county_overdose_month f JOIN {GOLD}.dim_county d "
        "USING (county_code) WHERE county_code = '51019' AND month_end = DATE '2025-03-31'"
    ) == [("Bedford", int(twice[0]["provisional_drug_overdose"]))]
    # A county of Connecticut as it was before 2022
    assert ctx.rows(f"SELECT place, has_measures FROM {GOLD}.dim_county WHERE county_code = '09001'") == [
        ("Fairfield, Connecticut", False)
    ]


def test_death_rates_by_cause_age_and_state(run):
    ctx = run()
    said = {
        r["rate_type"]: r
        for r in table(RATES)
        if (r["cause_of_death"], r["year_and_quarter"], r["time_period"][:2]) == ("Suicide", "2025 Q2", "12")
    }
    assert ctx.rows(
        f"SELECT people, adjusted_rate, crude_rate FROM {GOLD}.fct_usa_death_rate WHERE cause = 'Suicide' "
        "AND quarter_end = DATE '2025-06-30' AND people IN ('everybody', 'men', '65 to 74') ORDER BY 1"
    ) == [
        ("65 to 74", None, float(said["Crude"]["rate_65_74"])),
        ("everybody", float(said["Age-adjusted"]["rate_overall"]), float(said["Crude"]["rate_overall"])),
        ("men", float(said["Age-adjusted"]["rate_sex_male"]), float(said["Crude"]["rate_sex_male"])),
    ]
    assert ctx.rows(
        f"SELECT adjusted_rate, rank_highest FROM {GOLD}.fct_state_death_rate WHERE cause = 'Suicide' "
        "AND quarter_end = DATE '2025-06-30' AND state_code = 'AK'"
    ) == [(float(said["Age-adjusted"]["rate_alaska"]), 1)]
    # The newest quarter lacks causes that take longer to find out.
    newest = dict(ctx.rows(f"SELECT cause, newest_quarter::VARCHAR FROM {GOLD}.dim_cause"))
    assert newest["Suicide"] == "2025-06-30" and newest["Cancer"] == "2025-09-30" and len(newest) == 21
    states = ctx.rows(f"SELECT count(DISTINCT state_code) FROM {GOLD}.fct_state_death_rate WHERE cause = 'Cancer'")
    assert states == [(51,)]


def test_only_what_changed_is_loaded_again(run, site):
    first = run()
    assert first.loaded.rows_out == sum(len(table(n)) for n in (PLACES, OVERDOSES, COUNTIES, RATES))
    site.sent.clear()
    assert run().loaded.message == "no data set has changed" and not site.sent
    site.changed[OVERDOSES] = "Wed, 13 Jan 2027 14:00:00 GMT"
    run()
    assert site.sent == [OVERDOSES]


def test_the_next_release_of_the_measures_is_found(run, site):
    run()
    site.sent.clear()
    known = json.loads(FILES["catalog.json"])
    new = {"id": "abcd-1234", "type": "dataset"}
    # The name has been written with and without a comma.
    new["name"] = "PLACES: Local Data for Better Health, County Data 2026 release"
    known["results"].insert(3, {"resource": new})
    site.files["catalog.json"] = json.dumps(known).encode()
    site.files["abcd-1234.csv"], site.changed["abcd-1234.csv"] = FILES[PLACES], CHANGED
    ctx = run()
    assert site.sent == ["abcd-1234.csv"]
    assert ctx.rows("SELECT DISTINCT dataset FROM lakehouse.brz_health.county_measures_raw") == [("abcd-1234 2026",)]


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("catalog.json", b'{"results": []}', "no release of PLACES"),
        ("catalog.json", b"<html>", "has another format"),
        (OVERDOSES, b'{"code": "feature_deprecated"}', "has another format"),
        (RATES, FILES[RATES].split(b"\n")[0], "has no rows"),
    ],
)
def test_an_answer_with_another_format_is_refused(run, site, name, content, message):
    site.files[name] = content
    with pytest.raises(source.SourceError, match=message):
        run()


def test_an_indicator_that_is_not_known_stops_the_run(run, site):
    run()
    site.files[OVERDOSES] = FILES[OVERDOSES].replace(b"Heroin (T40.1)", b"Heroin (T40.1, T40.9)")
    site.changed[OVERDOSES] = "Wed, 13 Jan 2027 14:00:00 GMT"
    with pytest.raises(DataQualityError, match="not known.*Heroin"):
        run()


def test_states_that_do_not_add_up_to_the_country_stop_the_run(run, monkeypatch):
    # The rows have four states and New York, so together they are far from the country.
    monkeypatch.setattr(mod.sql, "STATES", dict.fromkeys(["DE", "DC", "NY", "VT", "WY"]))
    with pytest.raises(DataQualityError, match="in all states"):
        run()
