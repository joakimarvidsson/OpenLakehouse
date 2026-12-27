"""The pipeline of new homes on real files of the source: all counties in 2010, 2024 and 2025 and in the months until
November of 2025 and 2026, and all states also in 1980. ``live.py`` asks the source."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_homes import pipeline as mod
from openlakehouse_homes import source
from pyiceberg.catalog.sql import SqlCatalog

FIXTURES = Path(__file__).parents[3] / "infra/compose/fixtures"
spec = importlib.util.spec_from_file_location("synthetic_api", FIXTURES / "synthetic_api.py")
synthetic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(synthetic)
GOLD, TRAVIS = "lakehouse.gld_homes", "48453"
WRITTEN = '<a href="{0}">{0}</a></td><td align="right">2025-06-26'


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
    """The site, with changes to its texts."""

    def __init__(self):
        self.edits, self.sent = {}, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/bps/", 1)[1]
        self.sent.append(path)
        status, body, _ = synthetic.permits(path)
        if path in self.edits:
            old, new = self.edits[path]
            assert old in body
            body = body.replace(old, new)
        return httpx.Response(status, content=body)

    def corrected(self, folder: str, name: str) -> None:
        """The Bureau wrote a file again."""
        line = WRITTEN.format(name)
        self.edits[f"{folder}/"] = (line.encode(), line.replace("2025-06-26", "2025-09-01").encode())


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
    folder = tmp_path_factory.mktemp("homes")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def line(path: str, *start: str) -> list[int]:
    """The numbers of a line as the source has it, read without the code of the plugin."""
    status, body, _ = synthetic.permits(path)
    assert status == 200
    n = 1 + len(start)
    rows = [[c.strip() for c in row.split(",")] for row in body.decode().splitlines()]
    (found,) = [r for r in rows if r[1:n] == list(start)]
    return [int(c) for c in found[-24:]]


def test_from_download_to_gold(loaded):
    ctx = loaded
    their = line("County/co2025a.txt", "48", "453")
    ((county, state, homes, houses, small, flats, value, pct, estimated),) = ctx.rows(
        "SELECT county, state_code, homes, single_homes, homes_2_to_4, apartments, value_usd, apartments_pct, "
        f"estimated_pct FROM {GOLD}.fct_county_year WHERE county_code = '{TRAVIS}' AND year = 2025"
    )
    assert (county, state) == ("Travis, Texas", "TX")
    assert (houses, small, flats) == (their[1], their[4] + their[7], their[10])
    assert homes == houses + small + flats == 15059 and value == sum(their[2:12:3])
    assert pct == round(100 * flats / homes, 1) and estimated == round(100 - 100 * sum(their[13::3]) / homes, 1)


def test_the_country_is_as_the_census_bureau_says(loaded):
    """1,478,000 homes in 2024 and 1,190,600 in 1980."""
    ctx = loaded
    years = dict(ctx.rows(f"SELECT year, homes FROM {GOLD}.fct_usa_year"))
    assert years == {1980: 1_190_600, 2010: 604_610, 2024: 1_478_000, 2025: 1_431_616}
    # The values of states are in thousands, and those of counties are not. A few offices belong to no county.
    for area in ("county", "state"):
        ((homes, value),) = ctx.rows(f"SELECT sum(homes), sum(value_usd) FROM {GOLD}.fct_{area}_year WHERE year = 2024")
        assert int(homes) == pytest.approx(1_478_000, rel=0.003) and int(value) == pytest.approx(384.6e9, rel=0.003)
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_state_year WHERE year = 2010") == [(51,)]  # not Puerto Rico


def test_the_months_so_far_are_told_against_the_same_months(loaded):
    ctx = loaded
    ((month, homes, before, change),) = ctx.rows(
        f"SELECT month_end::VARCHAR, homes, homes_year_before, homes_change_pct FROM {GOLD}.fct_usa_this_year"
    )
    assert (month, homes, before, change) == ("2026-11-30", 1_282_057, 1_308_274, -2.0)
    their, year_before = (sum(line(f"County/co{y}11y.txt", "48", "453")[1:12:3]) for y in (26, 25))
    assert ctx.rows(
        f"SELECT homes, homes_year_before FROM {GOLD}.fct_county_this_year WHERE county_code = '{TRAVIS}'"
    ) == [(their, year_before)]
    # They are in no table of whole years.
    assert ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_county_year") == [(2025,)]


def test_a_change_needs_the_year_before(loaded):
    assert loaded.rows(f"SELECT year, homes_change_pct FROM {GOLD}.fct_state_year WHERE state_code = 'TX' ORDER BY 1")[
        :3
    ] == [(1980, None), (2010, None), (2024, None)]


def test_names_are_those_of_the_other_tables(loaded):
    names = dict(loaded.rows(f"SELECT DISTINCT county_code, county FROM {GOLD}.fct_county_year"))
    assert {c: names[c] for c in ("22001", "24510", "32510", "35013", "51059", "51600", "09170", "29063")} == {
        "22001": "Acadia, Louisiana",
        "24510": "Baltimore city, Maryland",
        "32510": "Carson City, Nevada",
        "35013": "Doña Ana, New Mexico",
        "51059": "Fairfax, Virginia",
        "51600": "Fairfax city, Virginia",
        "09170": "South Central Connecticut, Connecticut",
        "29063": "DeKalb, Missouri",
    }
    # Offices that belong to no county are counted in their state only.
    assert not [c for c in names if c.endswith(("000", "999"))]


def test_a_file_is_loaded_once_and_again_when_it_changes(run):
    first = run()
    assert first.out[0].message.startswith("11 files")
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed"
    assert run.site.sent == ["County/", "State/"]
    run.site.corrected("County", "co2025a.txt")
    run.site.edits["County/co2025a.txt"] = (b"Travis County ", b"Travis County ")
    before = Ctx(run.catalog).rows("SELECT count(*) FROM lakehouse.brz_homes.permits_raw")
    assert run().out[0].message.startswith("1 files")
    assert Ctx(run.catalog).rows("SELECT count(*) FROM lakehouse.brz_homes.permits_raw") == before


def test_new_months_take_the_place_of_the_old_ones(run):
    """The files of October are replaced by those of November."""
    october = {"County/": (b"11y.txt", b"10y.txt"), "State/": (b"11y.txt", b"10y.txt")}
    run.site.edits = dict(october)
    answer = run.site.__call__

    def as_november(request):
        return answer(httpx.Request("GET", str(request.url).replace("10y.txt", "11y.txt")))

    ctx = steps(Ctx(run.catalog), as_november)
    assert ctx.rows(f"SELECT month_end::VARCHAR FROM {GOLD}.fct_usa_this_year") == [("2026-10-31",)]
    run.site.edits = {}
    ctx = run()
    assert ctx.rows(f"SELECT month_end::VARCHAR FROM {GOLD}.fct_usa_this_year") == [("2026-11-30",)]
    assert ctx.rows("SELECT DISTINCT so_far FROM lakehouse.brz_homes.permits_raw ORDER BY 1") == [(0,), (11,)]


def test_counties_that_do_not_add_up_stop_the_run(run):
    run()
    run.site.corrected("County", "co2024a.txt")
    run.site.edits["County/co2024a.txt"] = (b"\n2024,48,", b"\n2024,99,")
    with pytest.raises(DataQualityError, match="2024: "):
        run()
    ((homes,),) = Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_county_year WHERE year = 2024")
    assert homes > 3000  # Gold is as it was


def test_a_county_that_is_there_twice(run):
    """In 2014 and 2015 some have two lines, with an old and a new name. The same numbers count once."""
    _, body, _ = synthetic.permits("County/co2024a.txt")
    (travis,) = re.findall(rb"2024,48,453,.*\n", body)
    run.site.edits["County/co2024a.txt"] = (travis, travis + travis.replace(b"Travis County", b"Travis Area  "))
    ((homes,),) = run().rows(f"SELECT homes FROM {GOLD}.fct_county_year WHERE county_code = '{TRAVIS}' AND year = 2024")
    assert homes == sum(line("County/co2024a.txt", "48", "453")[1:12:3])
    numbers = travis.split(b",")
    numbers[7] = b"1"
    run.site.corrected("County", "co2024a.txt")
    run.site.edits["County/co2024a.txt"] = (travis, travis + b",".join(numbers))
    with pytest.raises(DataQualityError, match="48453 in 2024"):
        run()


def test_another_format_says_so(run):
    run.site.edits["State/st2024a.txt"] = (b"Alabama,", b"Alabama,1,")
    with pytest.raises(source.SourceError, match="State/st2024a.txt of the US Census Bureau has another format"):
        run()


def test_the_first_year_has_limits(run):
    assert mod.first_year({}) == 1980
    for year in (1979, 2099):
        with pytest.raises(ValueError, match="first_year"):
            mod.first_year({"first_year": year})
    ctx = run(first_year=2024)
    assert ctx.rows(f"SELECT year FROM {GOLD}.fct_usa_year ORDER BY 1") == [(2024,), (2025,)]
