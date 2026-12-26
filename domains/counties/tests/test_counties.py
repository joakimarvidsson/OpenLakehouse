"""The pipeline of US counties on real rows of the three agencies that were recorded once (public domain)."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.config import get_settings
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_counties import pipeline as mod
from openlakehouse_counties import source
from openlakehouse_counties.places import PARTS
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/us_counties.zip"
GOLD = "lakehouse.gld_us_counties"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "us_counties_medallion"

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
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


def zipped(table, body):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(zipfile.ZipInfo(f"{table}__ALL_AREAS_1969_2025.csv"), body)
    return out.getvalue()


@pytest.fixture
def run(tmp_path, monkeypatch):
    with zipfile.ZipFile(FIXTURE) as z:
        known = {name: z.read(name) for name in z.namelist()}

    def answer(request):
        name = request.url.path.rsplit("/", 1)[1]
        if name.endswith(".zip"):
            table = name.removesuffix(".zip")
            return httpx.Response(200, content=zipped(table, known[f"{table}.csv"]))
        if name.startswith("co-est"):
            found = name == "co-est2025-alldata.csv"
            return httpx.Response(200 if found else 404, content=known["people.csv"] if found else b"")
        return httpx.Response(200, content=known[name])

    for setting in ("bea_url", "census_url", "fhfa_counties_url"):
        monkeypatch.setattr(get_settings(), setting, "https://agency.test/files")
    monkeypatch.setattr(source, "client", lambda: httpx.Client(transport=httpx.MockTransport(answer)))
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go():
        ctx = Ctx(cat)
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    go.known, go.cat = known, cat
    return go


def bea(known, table, code, line):
    """A row of the BEA by year, read without the code under test."""
    header, *rows = csv.reader(io.StringIO(known[f"{table}.csv"].decode("latin-1")))
    (row,) = [r for r in rows if r[0].strip(' "') == code and r[4].strip() == line]
    return {y: v.strip() for y, v in zip(header, row, strict=True)}


def people(known):
    lines = csv.DictReader(io.StringIO(known["people.csv"].decode("latin-1")))
    return {r["STATE"] + r["COUNTY"]: r for r in lines}


def test_a_county_has_the_figures_of_all_three_agencies(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    ((place, region, n, income, share, gdp, births, moved),) = ctx.rows(
        "SELECT d.place, d.region, y.population, y.income_usd, y.income_vs_usa_pct, y.gdp_usd, y.births, "
        f"y.moved_within_usa FROM {GOLD}.fct_county_year y JOIN {GOLD}.dim_county d USING (county_code) "
        "WHERE y.county_code = '48201' AND y.year = 2025"
    )
    harris = people(run.known)["48201"]
    assert (place, region) == ("Harris, Texas", "South")
    assert (n, births, moved) == tuple(int(harris[c]) for c in ("POPESTIMATE2025", "BIRTHS2025", "DOMESTICMIG2025"))
    assert income == 1000 * float(bea(run.known, "CAINC1", "48201", "1")["2025"])
    assert gdp == 1000 * float(bea(run.known, "CAGDP1", "48201", "3")["2025"])
    usa = float(bea(run.known, "CAINC1", "00000", "3")["2025"])
    assert share == round(100 * float(bea(run.known, "CAINC1", "48201", "3")["2025"]) / usa, 1)


def test_counties_add_up_to_the_country_with_each_there_once(run):
    ctx = run()
    ((n, counties, total),) = ctx.rows(
        f"SELECT count(*), count(DISTINCT county_code), sum(population)::BIGINT FROM {GOLD}.fct_county_year "
        "WHERE year = 2025"
    )
    assert n == counties > 3100
    assert total == sum(int(r["POPESTIMATE2025"]) for r in people(run.known).values() if r["SUMLEV"] == "050")
    assert total == int(bea(run.known, "CAINC1", "00000", "2")["2025"])


def test_small_cities_are_counted_with_the_county_around_them(run):
    ctx = run()
    rows = ctx.rows(
        f"SELECT county_code, place, kind, area_code FROM {GOLD}.dim_county WHERE area_code = '51901' ORDER BY 1"
    )
    assert rows == [
        ("51003", "Albemarle County, Virginia", "part", "51901"),
        ("51540", "Charlottesville city, Virginia", "part", "51901"),
        ("51901", "Albemarle + Charlottesville, Virginia", "combined", "51901"),
    ]
    census = people(run.known)
    ((n, births, prices),) = ctx.rows(
        f"SELECT population, births, house_price_index FROM {GOLD}.fct_county_year "
        "WHERE county_code = '51901' AND year = 2025"
    )
    assert n == sum(int(census[c]["POPESTIMATE2025"]) for c in ("51003", "51540"))
    assert births == sum(int(census[c]["BIRTHS2025"]) for c in ("51003", "51540"))
    assert prices > 100
    parts = [p for members in PARTS.values() for p in members]
    assert len(parts) == len(set(parts)) and set(parts) <= set(census)
    # The largest comes first, because its house prices stand for all
    for members in PARTS.values():
        assert members[0] == max(members, key=lambda c: int(census[c]["POPESTIMATE2025"]))
    ((lost,),) = ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_county_year WHERE county_code NOT IN "
        f"(SELECT county_code FROM {GOLD}.dim_county WHERE kind <> 'part')"
    )
    assert lost == 0


def test_names_keep_their_letters_and_lose_the_notes(run):
    names = {code: name for code, name in run().rows(f"SELECT county_code, county_name FROM {GOLD}.dim_county")}
    assert names["35013"] == "Doña Ana"
    assert names["11001"] == "District of Columbia"
    assert names["51942"] == "Prince William, Manassas + Manassas Park"
    assert names["02013"] == "Aleutians East Borough"
    assert not [n for n in names.values() if "*" in n or n != n.strip()]


def test_the_counties_that_connecticut_gave_up_are_marked(run):
    rows = run().rows(
        f"SELECT is_current, count(*) FROM {GOLD}.dim_county WHERE state_code = 'CT' GROUP BY 1 ORDER BY 1"
    )
    assert rows == [(False, 8), (True, 9)]


def test_births_leave_out_the_three_months_after_the_census(run):
    rows = run().rows(
        f"SELECT year, count(births) > 0, count(population) FROM {GOLD}.fct_state_year WHERE year >= 2019 GROUP BY 1 "
        "ORDER BY 1"
    )
    assert [r[:2] for r in rows] == [(2019, False), (2020, False), (2021, True), (2024, True), (2025, True)]
    assert {r[2] for r in rows} == {51}


def test_house_prices_compare_with_five_years_before(run):
    ctx = run()
    ((index, year, five),) = ctx.rows(
        "SELECT house_price_index, house_price_change_pct, house_price_change_5y_pct "
        f"FROM {GOLD}.fct_county_year WHERE county_code = '48201' AND year = 2025"
    )
    old = dict(ctx.rows(f"SELECT year, house_price_index FROM {GOLD}.fct_county_year WHERE county_code = '48201'"))
    assert old[2000] == 100 and index == old[2025]
    assert year == pytest.approx(100 * (index / old[2024] - 1), abs=0.02)
    assert five == pytest.approx(100 * (index / old[2020] - 1), abs=0.02)


def test_a_file_that_is_loaded_already_is_not_stored_again(run):
    first = run()
    before = first.rows("SELECT count(*) FROM lakehouse.brz_us_counties.figures_raw")
    gold = first.rows(f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2 LIMIT 500")
    second = run()
    assert second.outcomes[0].rows_out == 0
    assert second.rows("SELECT count(*) FROM lakehouse.brz_us_counties.figures_raw") == before
    assert second.rows(f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2 LIMIT 500") == gold
    # One new file: the other three stay as they were
    run.known["people.csv"] = run.known["people.csv"].replace(b"Harris County", b"Harris  County")
    third = run()
    assert third.outcomes[0].message.endswith("1 of 4 files are new")
    assert third.rows(f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2 LIMIT 500") == gold


def test_a_state_without_its_counties_stops_the_run(run):
    ctx = run()
    gold = ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_county_year")
    lines = run.known["CAINC1.csv"].split(b"\n")
    run.known["CAINC1.csv"] = b"\n".join(x for x in lines if not re.match(rb'[ "]*48(?!000)\d{3}', x))
    with pytest.raises(DataQualityError, match="do not fit together"):
        run()
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_county_year") == gold


@pytest.mark.parametrize(
    ("name", "body", "message"),
    [
        ("CAINC1.csv", b"<html>Sorry</html>", "has another format"),
        ("people.csv", b"STATE,COUNTY\n01,001\n", "has another format"),
        ("hpi_at_county.xlsx", b"<html>Sorry</html>", "is not a workbook"),
    ],
)
def test_another_format_is_said_so(run, name, body, message):
    run.known[name] = body
    with pytest.raises(source.SourceError, match=message):
        run()


def test_the_newest_list_of_people_is_found_or_missed(run):
    http = source.client()
    assert source.fetch_people(http, "https://agency.test/files", 2027, 0).rows.num_rows > 0
    with pytest.raises(source.SourceError, match="not there for 2027 to 2029"):
        source.fetch_people(http, "https://agency.test/files", 2029, 0)


def test_every_column_is_explained():
    for schema, comment in mod.GOLD.values():
        assert "Bureau of Economic Analysis" in comment
        assert all(f.doc for f in schema.fields)
