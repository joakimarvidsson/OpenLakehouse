"""The pipeline of how Americans live on real rows of the source: the editions about 2024 and 2025 for all states and
some counties, cities and metro areas, and the one about 2020 to 2024 for all counties. ``live.py`` asks the source."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_households import pipeline as mod
from openlakehouse_households import source
from openlakehouse_households import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURES = Path(__file__).parents[3] / "infra/compose/fixtures"
spec = importlib.util.spec_from_file_location("synthetic_api", FIXTURES / "synthetic_api.py")
synthetic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(synthetic)
GOLD = "lakehouse.gld_households"
SHELLS = "2025/table-based-SF/documentation/ACS20251YR_Table_Shells.txt"
PEOPLE = "2024/table-based-SF/data/5YRData/acsdt5y2024-b01003.dat"
SCHOOLING = "2025/table-based-SF/data/1YRData/acsdt1y2025-c15003.dat"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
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


class Site:
    """The site, with changes to its files: old text and new text by path."""

    def __init__(self):
        self.edits, self.sent = {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/summary_file/", 1)[1]
        self.sent.append(path)
        status, body, _ = synthetic.site(synthetic.HOUSEHOLDS, path)
        if path in self.edits:
            old, new = self.edits[path]
            assert old.encode() in body
            body = body.replace(old.encode(), new.encode())
        return httpx.Response(status, content=body)


def steps(ctx: Ctx, site: Site) -> Ctx:
    ctx.out = [mod.ingest(ctx, httpx.MockTransport(site), wait_s=0), mod.refine(ctx), mod.build_gold(ctx)]
    assert all(ctx.checks.values()), ctx.checks
    return ctx


@pytest.fixture
def run(tmp_path):
    go = lambda **params: steps(Ctx(go.catalog, **params), go.site)  # noqa: E731
    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> Ctx:
    """One run for the tests that only read."""
    folder = tmp_path_factory.mktemp("households")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def test_the_figures_of_the_country_are_those_that_the_bureau_published(loaded):
    """Income, rent and poverty of 2024: https://www.census.gov/programs-surveys/acs."""
    rows = loaded.rows(
        "SELECT year, population, household_income_usd, rent_usd, poor_pct, home_value_usd, commute_minutes "
        f"FROM {GOLD}.fct_usa_year ORDER BY 1"
    )
    assert rows == [
        (2024, 340110990, 81604, 1487, 12.1, 360600, 27.2),
        (2025, 341784859, 84780, 1557, 11.8, 371100, 27.4),
    ]


def test_every_area_has_its_name(loaded):
    states = loaded.rows(f"SELECT count(*), count(DISTINCT state_code) FROM {GOLD}.fct_state_year WHERE year = 2025")
    assert states == [(51, 51)]  # with the District of Columbia, and without Puerto Rico
    counties = dict(loaded.rows(f"SELECT county_code, county FROM {GOLD}.fct_county_year"))
    assert len(counties) == 3144
    assert counties["48453"] == "Travis, Texas" and counties["11001"] == "District of Columbia"
    assert counties["35013"] == "Doña Ana, New Mexico" and counties["24510"] == "Baltimore city, Maryland"
    cities = dict(loaded.rows(f"SELECT city_code, city FROM {GOLD}.fct_city_year"))
    assert cities["4805000"] == "Austin, Texas" and cities["1836003"] == "Indianapolis, Indiana"
    metros = dict(loaded.rows(f"SELECT metro_code, metro FROM {GOLD}.fct_metro_year"))
    assert metros["12420"].startswith("Austin-") and metros["12420"].endswith(", TX")


def test_a_column_that_moved_is_found_by_its_meaning(loaded):
    """In 2025 the two classes below grade 1 became one, so in the long table every column after them moved."""
    with source.client(httpx.MockTransport(Site())) as http:
        url = "https://x/summary_file"
        old = source.columns(http, url, source.Edition(2024, 5, ""))["degree"]
        new = source.columns(http, url, source.Edition(2025, 1, ""))["degree"]
    assert [label for _, label in old] == [label for _, label in new] and old[0][0] == "B15003_022"
    share = dict(loaded.rows(f"SELECT year, degree_pct FROM {GOLD}.fct_usa_year"))
    assert share == {2024: 36.8, 2025: 37.4}


def test_a_change_within_the_margins_is_not_called_clear(loaded):
    rows = loaded.rows(
        "SELECT b.rent_usd - a.rent_usd, a.rent_margin_usd AS m1, b.rent_margin_usd AS m2, b.rent_change_is_clear, "
        f"b.rent_change_pct, a.rent_usd FROM {GOLD}.fct_city_year a JOIN {GOLD}.fct_city_year b USING (city_code) "
        "WHERE a.year = 2024 AND b.year = 2025 AND b.rent_change_pct IS NOT NULL"
    )
    assert len(rows) > 50 and {r[3] for r in rows} == {True, False}
    for change, m1, m2, clear, pct, before in rows:
        assert clear == (change**2 > m1**2 + m2**2)
        assert pct == pytest.approx(100 * change / before, abs=0.051)
    assert loaded.rows(f"SELECT count(rent_change_pct) FROM {GOLD}.fct_state_year WHERE year = 2024") == [(0,)]


def test_shares_are_worked_out_from_the_file(loaded):
    """Tenants of Austin who pay half of their income or more, from the lines of the source."""
    name = "2025/table-based-SF/data/1YRData/acsdt1y2025-b25070.dat"
    head, *lines = synthetic.site(synthetic.HOUSEHOLDS, name)[1].decode().splitlines()
    (row,) = [dict(zip(head.split("|"), x.split("|"), strict=True)) for x in lines if x.startswith("1600000US4805000")]
    half, every, unknown = (int(row[f"B25070_E0{n}"]) for n in ("10", "01", "11"))
    ((share, over_30),) = loaded.rows(
        f"SELECT rent_over_50_pct, rent_over_30_pct FROM {GOLD}.fct_city_year WHERE city = 'Austin, Texas' "
        "AND year = 2025"
    )
    assert share == pytest.approx(100 * half / (every - unknown), abs=0.051) and over_30 > share


def test_what_the_bureau_does_not_know_stays_empty(loaded):
    """-666666666 stands for an estimate that is not there."""
    raw = "lakehouse.brz_households.survey_raw"
    ((hidden,),) = loaded.rows(f"SELECT count(*) FROM {raw} WHERE part = 'rent' AND estimate LIKE '-%'")
    ((empty, lowest),) = loaded.rows(f"SELECT count(*) - count(rent_usd), min(rent_usd) FROM {GOLD}.fct_county_year")
    assert hidden >= empty > 0 and lowest > 0


def test_an_edition_is_loaded_once_until_it_changes(run):
    first = run()
    assert first.out[0].message.startswith("3 editions")
    run.site.sent.clear()
    assert run().out[0].message == "no new edition" and not [p for p in run.site.sent if p.endswith(".dat")]
    folder = "2024/table-based-SF/data/1YRData/"
    run.site.edits[folder] = ("2025-06-26 08:00", "2025-09-26 08:00")
    assert run().out[0].message.startswith("1 editions")


def test_an_edition_that_is_not_complete_waits(run):
    folder = "2025/table-based-SF/data/1YRData/"
    run.site.edits[folder] = ("acsdt1y2025-b25064.dat", "acsdt1y2025-b99999.dat")
    ctx = run()
    assert ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_state_year") == [(2024,)]


def test_a_table_with_other_columns_stops_the_run(run):
    run.site.edits[SHELLS] = ("|Unemployed|", "|Without work|")
    with pytest.raises(source.SourceError, match="B23025 of 2025 has 0 columns of 'Unemployed' instead of 1"):
        run()


def test_areas_that_do_not_add_up_stop_the_run_and_gold_stays(run):
    before = run().rows(f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2")
    line = next(
        x
        for x in synthetic.site(synthetic.HOUSEHOLDS, PEOPLE)[1].decode().splitlines()
        if x.startswith("0500000US48453")
    )
    run.site.edits[PEOPLE] = (line, line.replace("48453|1", "48453|9"))
    run.site.edits["2024/table-based-SF/data/5YRData/"] = ("2025-06-26 08:00", "2025-09-26 08:00")
    ctx = Ctx(run.catalog)
    mod.ingest(ctx, httpx.MockTransport(run.site), wait_s=0)
    with pytest.raises(DataQualityError, match="2024: 334,922,499 people in the country"):
        mod.refine(ctx)
    assert ctx.rows(f"SELECT * FROM {GOLD}.fct_county_year ORDER BY 1, 2") == before


def test_the_small_areas_at_the_end_of_a_file_are_not_read():
    """They are nine tenths of it. The fixture has two such lines after the last county."""
    body = synthetic.site(synthetic.HOUSEHOLDS, PEOPLE)[1].decode()
    assert re.findall(r"^\d{3}", body, re.M)[-1] > "050"
    with source.client(httpx.MockTransport(Site())) as http:
        rows = source.load(http, "https://x/summary_file", source.Edition(2024, 5, ""), wait_s=0)
    assert set(rows["area"].to_pylist()) == {"usa", "state", "county"}


def test_every_figure_has_a_description_and_uses_known_parts():
    assert len({f.name for f in sql.FIGURES}) == len(sql.FIGURES)
    words = {w for f in sql.FIGURES for w in re.findall(r"[a-z]\w+", f.sql)} - {"round", "nullif"}
    assert {w.removeprefix("m_") for w in words} == set(source.PARTS)


def test_the_first_year_has_a_limit():
    with pytest.raises(ValueError, match="2021 or later"):
        mod.first_year({"first_year": 2019})
