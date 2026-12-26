"""The pipeline of emissions on real rows of the Global Carbon Budget and Jones et al. that were recorded once
(CC BY 4.0)."""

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
from openlakehouse_emissions import pipeline as mod
from openlakehouse_emissions import source
from pyiceberg.catalog.sql import SqlCatalog

FIXTURE = Path(__file__).parents[3] / "infra/compose/fixtures/emissions.zip"
GOLD = "lakehouse.gld_emissions"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "emissions_medallion"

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


@pytest.fixture
def run(tmp_path, monkeypatch):
    with zipfile.ZipFile(FIXTURE) as z:
        known = {"body": z.read(source.FILE)}
    monkeypatch.setattr(get_settings(), "emissions_url", "https://owid.test/co2/")
    monkeypatch.setattr(
        source,
        "client",
        lambda: httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=known["body"]))),
    )
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go():
        ctx = Ctx(cat)
        ctx.outcomes = [step.fn(ctx) for step in mod.pipeline.steps]
        return ctx

    go.known = known
    return go


def delivered(known, name, year):
    """A row of the file, read without the code under test."""
    rows = csv.DictReader(io.StringIO(known["body"].decode()))
    return next(r for r in rows if r["country"] == name and r["year"] == str(year))


def edit(known, change):
    """The file with other rows. ``change`` gets each row and gives it back, or None to leave it out."""
    rows = csv.DictReader(io.StringIO(known["body"].decode()))
    out = io.StringIO()
    writer = csv.DictWriter(out, rows.fieldnames, lineterminator="\n")
    writer.writeheader()
    writer.writerows(r for r in map(change, rows) if r)
    known["body"] = out.getvalue().encode()


def test_a_country_has_its_figures_in_tonnes(run):
    ctx = run()
    assert all(ctx.checks.values()), ctx.checks
    ((name, code, co2, change, person, share, gas),) = ctx.rows(
        "SELECT a.area_name, a.country_code, y.co2_tonnes, y.co2_change_pct, y.co2_per_person_tonnes, "
        f"y.share_of_world_pct, y.gas_tonnes FROM {GOLD}.fct_area_year y JOIN {GOLD}.dim_area a USING (area_code) "
        "WHERE y.area_code = 'SWE' AND y.year = 2025"
    )
    now, before, world = (
        float(delivered(run.known, n, y)["co2"]) for n, y in (("Sweden", 2025), ("Sweden", 2024), ("World", 2025))
    )
    row = delivered(run.known, "Sweden", 2025)
    assert (name, code) == ("Sweden", "SWE")
    assert co2 == pytest.approx(1e6 * now, abs=1) and gas == pytest.approx(1e6 * float(row["gas_co2"]), abs=1)
    assert change == pytest.approx(100 * (now / before - 1), abs=0.006)
    assert person == pytest.approx(1e6 * now / float(row["population"]), abs=0.0006)
    assert share == pytest.approx(100 * now / world, abs=0.0006)


def test_the_newest_year_has_no_gases_yet(run):
    rows = run().rows(
        "SELECT year, consumption_tonnes > co2_tonnes, consumption_vs_co2_pct > 0, warming_celsius > 0, "
        f"greenhouse_gases_per_person_tonnes > co2_per_person_tonnes FROM {GOLD}.fct_area_year "
        "WHERE area_code = 'SWE' AND year >= 2024 ORDER BY 1"
    )
    assert rows == [(2024, True, True, True, True), (2025, None, None, None, None)]


def test_countries_ships_and_planes_are_the_world_once(run):
    ctx = run()
    ((parts, world),) = ctx.rows(
        "SELECT sum(y.co2_tonnes) FILTER (a.kind IN ('country', 'transport')), "
        f"sum(y.co2_tonnes) FILTER (a.kind = 'world') FROM {GOLD}.fct_area_year y JOIN {GOLD}.dim_area a "
        "USING (area_code) WHERE y.year = 2025"
    )
    assert parts == pytest.approx(world, rel=0.005)
    kinds = dict(ctx.rows(f"SELECT kind, count(*) FROM {GOLD}.dim_area GROUP BY 1"))
    assert kinds["country"] > 200 and (kinds["world"], kinds["group"], kinds["transport"]) == (1, 1, 2)
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_area WHERE (kind = 'country') <> (country_code IS NOT NULL)") == [
        (0,)
    ]
    assert ctx.rows(f"SELECT country_code FROM {GOLD}.dim_area WHERE area_name = 'Kosovo'") == [("XKX",)]


def test_groups_that_overlap_stay_in_bronze(run):
    ctx = run()
    assert ctx.rows("SELECT count(*) > 0 FROM lakehouse.brz_emissions.areas_raw WHERE country = 'Asia'") == [(True,)]
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_area WHERE area_name IN ('Asia', 'High-income countries')") == [
        (0,)
    ]


def test_a_country_without_any_co2_is_not_there(run):
    ctx = run()
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.dim_area WHERE area_code = 'MCO'") == [(0,)]
    ((lost,),) = ctx.rows(
        f"SELECT count(*) FROM {GOLD}.fct_area_year WHERE area_code NOT IN (SELECT area_code FROM {GOLD}.dim_area)"
    )
    assert lost == 0


def test_only_columns_with_open_terms_are_stored(run):
    names = {f.name for f in run().catalog.load_table(mod.BRONZE).schema().fields}
    assert names == {*source.COLUMNS, "edition", "_batch_id", "_ingested_at"}
    assert not [n for n in names if "energy" in n or n == "gdp"]


def test_a_file_that_is_loaded_already_is_not_stored_again(run):
    first = run()
    count = "SELECT count(*) FROM lakehouse.brz_emissions.areas_raw"
    gold = f"SELECT * FROM {GOLD}.fct_area_year ORDER BY 1, 2 LIMIT 500"
    before, had = first.rows(count), first.rows(gold)
    second = run()
    assert second.outcomes[0].rows_out == 0
    assert second.rows(count) == before and second.rows(gold) == had
    # A new edition: both stay in Bronze, and Gold has the newest one once
    edit(run.known, lambda r: r | {"country": "Czech Republic"} if r["country"] == "Czechia" else r)
    third = run()
    assert third.rows(count) == [(2 * before[0][0],)]
    assert third.rows(f"SELECT area_name FROM {GOLD}.dim_area WHERE area_code = 'CZE'") == [("Czech Republic",)]
    assert third.rows(gold) == had


def test_bad_rows_are_set_aside_with_the_reason(run):
    bad = {
        ("Malta", "2025"): {"co2": "about 40"},
        ("Iceland", "2025"): {"coal_co2": "-3"},
        ("Fiji", "2025"): {"year": "next"},
    }
    edit(run.known, lambda r: r | bad.get((r["country"], r["year"]), {}))
    ctx = run()
    assert ctx.rows("SELECT area_name, year, reason FROM lakehouse.slv_emissions.rejects ORDER BY 1") == [
        ("Fiji", "next", "unreadable year"),
        ("Iceland", "2025", "impossible amount"),
        ("Malta", "2025", "not a number"),
    ]


def test_a_world_without_china_stops_the_run(run):
    ctx = run()
    gold = ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_area_year")
    edit(run.known, lambda r: None if r["country"] == "China" else r)
    with pytest.raises(DataQualityError, match="do not fit together"):
        run()
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_area_year") == gold


@pytest.mark.parametrize("body", [b"<html>Sorry</html>", b"country,year\nSweden,2025\n"])
def test_another_format_is_said_so(run, body):
    run.known["body"] = body
    with pytest.raises(source.SourceError, match="has another format|cannot be read"):
        run()


def test_every_column_is_explained():
    for schema, comment in mod.GOLD.values():
        assert "Global Carbon Budget" in comment and "CC BY 4.0" in comment
        assert all(f.doc for f in schema.fields)
