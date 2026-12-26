"""The countries pipeline on a part of the World Bank's data of December 2026: 12 countries and 3 groups since 2015 (CC
BY 4.0, values unchanged). ``live.py`` asks the World Bank itself."""

from __future__ import annotations

import json
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_countries import pipeline as mod
from openlakehouse_countries import source
from openlakehouse_countries.indicators import INDICATORS
from pyiceberg.catalog.sql import SqlCatalog

ZIPPED = zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/world_bank_wdi.zip")
FILES = {n.removesuffix(".json"): json.loads(ZIPPED.read(n)) for n in ZIPPED.namelist()}
FACTS = "SELECT * FROM lakehouse.gld_countries.fct_country_indicator ORDER BY ALL"
POPULATION, DEBT = "SP.POP.TOTL", "GC.DOD.TOTL.GD.ZS"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "countries_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges = {}, []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.execute(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


def edited(change, code=POPULATION, edition="2027-01-20"):
    """A newer edition, in which ``change(rows)`` was done to one figure."""
    files = json.loads(json.dumps(FILES))
    for name, (about, _) in files.items():
        if name.startswith("values-"):
            about["lastupdated"] = edition
    change(files[f"values-{code}"][1])
    return files


def of(rows, country, year):
    return next(r for r in rows if (r["countryiso3code"], r["date"]) == (country, str(year)))


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(files=FILES, page=None):
        def answer(r: httpx.Request) -> httpx.Response:
            *_, kind, last = r.url.path.split("/")
            name = "country" if last == "country" else f"{'values' if '/all/' in r.url.path else kind}-{last}"
            if name not in files:
                return httpx.Response(200, json=[{"message": [{"id": "120", "value": "Invalid value"}]}])
            about, rows = files[name]
            if page and name.startswith("values-"):
                n = int(r.url.params["page"])
                about, rows = {**about, "page": n, "pages": -(-len(rows) // page)}, rows[(n - 1) * page : n * page]
            return httpx.Response(200, json=[about, rows])

        ctx = Ctx(cat, {})
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


def test_the_location_dimension(run):
    ctx = run()
    assert ctx.rows(
        "SELECT country_code, country_name, iso2, is_group, region, income_group, capital, round(latitude, 1) "
        "FROM lakehouse.gld_countries.dim_country WHERE country_code IN ('SWE', 'WLD') ORDER BY 1"
    ) == [
        ("SWE", "Sweden", "SE", False, "Europe & Central Asia", "High income", "Stockholm", 59.3),
        ("WLD", "World", "1W", True, None, None, None, None),
    ]
    assert ctx.rows("SELECT count(*), count_if(is_group)::BIGINT FROM lakehouse.gld_countries.dim_country") == [
        (296, 79)
    ]


def test_figures_become_facts_that_join_to_both_dimensions(run):
    ctx = run()
    # The World Bank's own numbers.
    assert ctx.rows(
        "SELECT country_name, name, unit, value, change_1y, rank_in_world "
        "FROM lakehouse.gld_countries.fct_country_indicator JOIN lakehouse.gld_countries.dim_country "
        "USING (country_code) JOIN lakehouse.gld_countries.dim_indicator USING (indicator_code) "
        f"WHERE indicator_code = '{POPULATION}' AND year = 2024 AND country_code IN ('CHN', 'WLD', 'USA') "
        "ORDER BY rank_in_world NULLS LAST"
    )[:2] == [
        ("China", "population", "people", 1408975000.0, -1735000.0, 2),
        ("United States", "population", "people", 340003797.0, 3248745.0, 3),
    ]
    facts, joined = ctx.rows(
        "SELECT count(*) FROM lakehouse.gld_countries.fct_country_indicator UNION ALL SELECT count(*) "
        "FROM lakehouse.gld_countries.fct_country_indicator JOIN lakehouse.gld_countries.dim_country "
        "USING (country_code) JOIN lakehouse.gld_countries.dim_indicator USING (indicator_code)"
    )
    assert facts == joined and facts[0] > 3000 and all(ctx.checks.values()), ctx.checks


def test_one_row_for_a_country_and_year_has_every_figure(run):
    ctx = run()
    assert ctx.rows(
        "SELECT population, round(gdp_usd / 1e12, 2), round(life_expectancy_years, 1), round(inflation_pct, 1) "
        "FROM lakehouse.gld_countries.fct_country_year WHERE country_code = 'USA' AND year = 2024"
    ) == [(340003797.0, 29.3, 78.9, 2.9)]
    columns = [f.name for f in run.catalog.load_table(mod.PROFILE).schema().fields]
    assert columns == ["country_code", "year", *(i.name for i in INDICATORS)]


def test_groups_that_come_without_their_long_code_are_found(run):
    assert run().rows(
        "SELECT country_name, count(*) FROM lakehouse.gld_countries.fct_country_indicator "
        f"JOIN lakehouse.gld_countries.dim_country USING (country_code) WHERE indicator_code = '{POPULATION}' "
        "AND country_code = 'HIC' GROUP BY 1"
    ) == [("High income", 11)]


def test_impossible_values_of_the_real_data_are_set_aside(run):
    """Somalia's debt of 1,220,628% of its economy, and research spending of 119 million percent in a group."""
    found = run().rows(
        "SELECT indicator_code, country, year, reason FROM lakehouse.slv_countries.rejects "
        "WHERE country_code IN ('EAR', 'SOM') ORDER BY ALL LIMIT 4"
    )
    assert found == [
        ("GB.XPD.RSDV.GD.ZS", "Early-demographic dividend", "2015", "impossible value"),
        ("GB.XPD.RSDV.GD.ZS", "Early-demographic dividend", "2016", "impossible value"),
        (DEBT, "Somalia, Fed. Rep.", "2021", "impossible value"),
        (DEBT, "Somalia, Fed. Rep.", "2022", "impossible value"),
    ]


@pytest.mark.parametrize(
    "change, reason",
    [
        ({"value": "many"}, "not a number"),
        ({"value": -5}, "impossible value"),
        ({"date": "2024Q1"}, "unreadable year"),
        ({"countryiso3code": "XXX"}, "unknown country"),
        ({"date": "2023"}, "more than one value"),
    ],
)
def test_bad_values_are_set_aside(run, change, reason):
    ctx = run(edited(lambda rows: of(rows, "SWE", 2024).update(change)))
    found = ctx.rows(
        f"SELECT DISTINCT country, reason FROM lakehouse.slv_countries.rejects WHERE indicator_code = '{POPULATION}'"
    )
    assert found == [("Sweden", reason)]


def test_an_edition_is_stored_once_and_a_newer_one_replaces_values(run):
    first = run()
    stored = first.rows("SELECT count(*) FROM lakehouse.brz_countries.values_raw")
    again = run()
    assert again.out[0].message == "this edition is loaded already" and again.rows(FACTS) == first.rows(FACTS)
    assert again.rows("SELECT count(*) FROM lakehouse.brz_countries.values_raw") == stored

    newer = run(edited(lambda rows: of(rows, "SWE", 2024).update(value=10_600_000)))
    q = "SELECT population FROM lakehouse.gld_countries.fct_country_year WHERE country_code = 'SWE' AND year = 2024"
    assert newer.rows(q) == [(10_600_000.0,)] and len(newer.rows(FACTS)) == len(first.rows(FACTS))
    assert newer.rows("SELECT count(*) FROM lakehouse.brz_countries.values_raw") == [(2 * stored[0][0],)]


def test_long_answers_come_in_pages(run):
    whole = run().rows("SELECT count(*) FROM lakehouse.brz_countries.values_raw")
    paged = run(edited(lambda rows: None), page=50)
    assert paged.rows("SELECT count(*) FROM lakehouse.brz_countries.values_raw") == [(2 * whole[0][0],)]


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(FACTS)

    def broken(files):
        for name, (_, rows) in files.items():
            if name.startswith("values-"):
                for r in rows[::9]:
                    r["value"] = "?"
        return files

    with pytest.raises(DataQualityError, match="broke a rule"):
        run(broken(edited(lambda rows: None)))
    with pytest.raises(DataQualityError, match="has no values of SP.POP.TOTL"):
        run(edited(lambda rows: rows.clear(), edition="2027-02-20"))
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_an_unknown_format_is_an_error(run):
    with pytest.raises(source.SourceError, match="unknown format"):
        run({n: f for n, f in FILES.items() if n != f"values-{POPULATION}"})
    with pytest.raises(source.SourceError, match="does not describe the figure"):
        run({**FILES, f"indicator-{POPULATION}": [{"pages": 1}, []]})
    with pytest.raises(source.SourceError, match="describes countries in an unknown format"):
        run({**FILES, "country": [{"pages": 1}, [{"id": "SWE"}]]})


def test_every_figure_has_its_own_name_and_a_range():
    assert len({i.code for i in INDICATORS}) == len({i.name for i in INDICATORS}) == len(INDICATORS)
    assert all(re.fullmatch("[a-z][a-z0-9_]+", i.name) and i.low < i.high for i in INDICATORS)
