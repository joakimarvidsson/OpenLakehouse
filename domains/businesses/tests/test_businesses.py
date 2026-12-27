"""The business pipeline on real rows of the source for 2015, 2022 and 2023: all counties and states together, and six
counties and three states by industry. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import importlib.util
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_businesses import pipeline as mod
from openlakehouse_businesses import source
from openlakehouse_businesses import transforms as sql
from pyiceberg.catalog.sql import SqlCatalog

FIXTURES = Path(__file__).parents[3] / "infra/compose/fixtures"
spec = importlib.util.spec_from_file_location("synthetic_api", FIXTURES / "synthetic_api.py")
synthetic = importlib.util.module_from_spec(spec)
spec.loader.exec_module(synthetic)
with zipfile.ZipFile(FIXTURES / "us_businesses.zip") as z:
    TEXTS = {name: z.read(name).decode("cp1252") for name in z.namelist()}
GOLD = "lakehouse.gld_business"
CLARK, WHITFIELD, CAPITOL = "32003", "13313", "09110"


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
        path = request.url.path.split("/cbp/", 1)[1]
        self.sent.append(path)
        status, body, _ = synthetic.businesses(path)
        for part, (old, new) in self.edits.items():
            if part != path:
                continue
            if path.endswith(".zip"):
                with zipfile.ZipFile(io.BytesIO(body)) as z:
                    (name,) = z.namelist()
                    text = z.read(name)
                assert old in text
                packed = io.BytesIO()
                with zipfile.ZipFile(packed, "w") as z:
                    z.writestr(name, text.replace(old, new, 1))
                body = packed.getvalue()
            else:
                assert old in body
                body = body.replace(old, new, 1)
        return httpx.Response(status, content=body)


def steps(ctx: Ctx, site: Site) -> Ctx:
    ctx.out = [mod.ingest(ctx, httpx.MockTransport(site), wait_s=0), mod.refine(ctx), mod.build_gold(ctx)]
    assert all(ctx.checks.values()), ctx.checks
    return ctx


@pytest.fixture
def run(tmp_path):
    go = lambda: steps(Ctx(go.catalog), go.site)  # noqa: E731
    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


@pytest.fixture(scope="module")
def loaded(tmp_path_factory) -> Ctx:
    """One run for the tests that only read."""
    folder = tmp_path_factory.mktemp("businesses")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def line(area: str, year: int, **keys: str) -> dict[str, str]:
    """A row as the source has it, read without the code of the plugin."""
    rows = csv.DictReader(io.StringIO(TEXTS[f"datasets/{year}/cbp{year % 100}{area}.txt"].lower()))
    (found,) = [r for r in rows if all(r[k] == v for k, v in keys.items())]
    return found


def test_from_download_to_gold(loaded):
    ctx = loaded
    assert ctx.rows(f"SELECT year, count(*) FROM {GOLD}.fct_county_year GROUP BY 1 ORDER BY 1") == [
        (2015, 3142),
        (2022, 3142),
        (2023, 3142),
    ]
    their = line("co", 2023, fipstate="32", fipscty="003", naics="7211//")
    ((county, state, name, sector, places, jobs, wages, pay),) = ctx.rows(
        "SELECT county, state_code, industry, sector, establishments, employees, payroll_usd, pay_per_employee_usd "
        f"FROM {GOLD}.fct_county_industry_year WHERE county_code = '{CLARK}' AND year = 2023 AND industry_code = '7211'"
    )
    assert (county, state, name, sector) == (
        "Clark, Nevada",
        "NV",
        "Traveler Accommodation",
        "Accommodation and Food Services",
    )
    assert (places, jobs, wages) == (int(their["est"]), int(their["emp"]), int(their["ap"]) * 1000)
    assert pay == round(wages / jobs)


def test_what_a_county_is_known_for(loaded):
    """Dalton in Whitfield, Georgia makes most carpets of the country, and Las Vegas has hotels."""
    ctx = loaded
    for county, industry in ((WHITFIELD, "Textile Furnishings Mills"), (CLARK, "Traveler Accommodation")):
        ((found, times),) = ctx.rows(
            f"SELECT industry, times_usa_share FROM {GOLD}.fct_county_industry_year WHERE county_code = '{county}' "
            "AND year = 2023 AND employees > 5000 ORDER BY times_usa_share DESC LIMIT 1"
        )
        assert found == industry and times > 9
    jobs, total = (int(line("co", 2023, fipstate="13", fipscty="313", naics=n)["emp"]) for n in ("3141//", "------"))
    usa = [
        r
        for r in csv.DictReader(io.StringIO(TEXTS["datasets/2023/cbp23us.txt"]))
        if r["lfo"] == "-" and (r["naics"] == "------" or re.fullmatch(r"3141\d\d", r["naics"]))
    ]
    all_jobs = next(int(r["emp"]) for r in usa if r["naics"] == "------")
    carpets = sum(int(r["emp"]) for r in usa if r["naics"] != "------")
    ((times,),) = ctx.rows(
        f"SELECT times_usa_share FROM {GOLD}.fct_county_industry_year "
        f"WHERE county_code = '{WHITFIELD}' AND year = 2023 AND industry_code = '3141'"
    )
    assert times == round(jobs / total / (carpets / all_jobs), 2)


def test_the_country_is_as_the_census_bureau_says(loaded):
    """8,361,342 establishments with 139,831,742 employees in 2023."""
    ctx = loaded
    ((places, jobs, change),) = ctx.rows(
        f"SELECT establishments, employees, employees_change_pct FROM {GOLD}.fct_usa_year WHERE year = 2023"
    )
    assert (places, jobs, change) == (8_361_342, 139_831_742, 3.0)
    # The sectors are all of it, and none is counted twice.
    assert ctx.rows(
        f"SELECT count(*), sum(establishments), sum(employees) FROM {GOLD}.fct_usa_sector_year WHERE year = 2023"
    ) == [(20, places, jobs)]
    assert ctx.rows(f"SELECT DISTINCT sector_code FROM {GOLD}.fct_usa_sector_year WHERE sector = 'Manufacturing'") == [
        ("31-33",)
    ]
    ((largest,),) = ctx.rows(
        f"SELECT largest_sector FROM {GOLD}.fct_county_year WHERE county = 'Clark, Nevada' LIMIT 1"
    )
    assert largest == "Accommodation and Food Services"


def test_a_secret_number_is_empty_and_not_zero(loaded):
    ctx = loaded
    secret = [
        r["naics"].rstrip("/")
        for r in csv.DictReader(io.StringIO(TEXTS["datasets/2015/cbp15co.txt"].lower()))
        if r["fipstate"] + r["fipscty"] == CLARK and r["emp_nf"] == "d" and re.fullmatch(r"\d{4}//", r["naics"])
    ]
    assert secret
    rows = ctx.rows(
        f"SELECT employees, pay_per_employee_usd, establishments > 0 FROM {GOLD}.fct_county_industry_year "
        f"WHERE county_code = '{CLARK}' AND year = 2015 AND industry_code IN ({', '.join(map(repr, secret))})"
    )
    assert len(rows) == len(secret) and set(rows) == {(None, None, True)}


def test_connecticut_has_counties_and_then_regions(loaded):
    ctx = loaded
    names = dict(
        ctx.rows(
            f"SELECT year, list(DISTINCT county ORDER BY county) FROM {GOLD}.fct_county_year "
            "WHERE state_code = 'CT' GROUP BY 1"
        )
    )
    assert "Hartford, Connecticut" in names[2015] and "Capitol, Connecticut" in names[2023]
    # Nothing to compare in the first year that is there, or with regions that are new.
    assert ctx.rows(
        f"SELECT employees_change_pct IS NULL FROM {GOLD}.fct_county_year WHERE county_code = '09110' ORDER BY year"
    ) == [(True,), (False,)]
    # Businesses that work in the whole state are in no county, but in the state.
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_county_year WHERE county_code LIKE '%999'") == [(0,)]


def test_every_fact_has_its_industry(loaded):
    ctx = loaded
    for join in mod.pipeline.joins:
        if join.to == mod.INDUSTRY:
            assert ctx.rows(
                f"SELECT count(*) FROM lakehouse.{join.table} f ANTI JOIN lakehouse.{join.to} d "
                f"ON f.{join.column} = d.{join.to_column or join.column}"
            ) == [(0,)]
    assert ctx.rows(
        f"SELECT industry, level, industry_group, sector FROM {GOLD}.dim_industry WHERE industry_code IN "
        "('312120', '3121') ORDER BY 2"
    ) == [
        ("Beverage Manufacturing", "group", "Beverage Manufacturing", "Manufacturing"),
        ("Breweries", "industry", "Beverage Manufacturing", "Manufacturing"),
    ]


def test_a_file_is_loaded_once_and_again_when_it_changes(run):
    first = run()
    assert not first.out[0].message.startswith("no file")
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed"
    assert not [p for p in run.site.sent if p.endswith(".zip")]
    run.site.edits["datasets/2023/"] = (
        b'cbp23us.zip</a></td><td align="right">2025-06-26',
        b'cbp23us.zip</a></td><td align="right">2025-09-01',
    )
    run.site.sent.clear()
    run()
    assert [p for p in run.site.sent if p.endswith(".zip")] == ["datasets/2023/cbp23us.zip"]


def test_a_year_without_all_files_is_not_ready(run):
    run.site.edits["datasets/2023/"] = (b"cbp23st.zip", b"cbp23xx.zip")
    ctx = run()
    assert ctx.rows(f"SELECT max(year) FROM {GOLD}.fct_usa_year") == [(2022,)]


def test_counties_that_do_not_add_up_stop_the_run(run):
    run()
    text = TEXTS["datasets/2023/cbp23co.txt"]
    (total,) = re.findall(r'"32","003","------".*\n', text)
    run.site.edits = {
        "datasets/2023/": (
            b'cbp23co.zip</a></td><td align="right">2025-06-26',
            b'cbp23co.zip</a></td><td align="right">2025-09-01',
        ),
        "datasets/2023/cbp23co.zip": (total.encode(), b""),
    }
    with pytest.raises(DataQualityError, match="2023: "):
        run()
    ((jobs,),) = Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_county_year WHERE year = 2023")
    assert jobs == 3142  # Gold is as it was


def test_an_industry_without_a_name_stops_the_run(run):
    run.site.edits["technical-documentation/reference/naics-descriptions/naics2017.txt"] = (b'"7211//"', b'"7219//"')
    run.site.edits["technical-documentation/reference/naics-descriptions/naics2012.txt"] = (b'"7211//"', b'"7219//"')
    with pytest.raises(DataQualityError, match="no name for 7211"):
        run()


def test_another_format_says_so(run):
    run.site.edits["datasets/2015/cbp15co.zip"] = (b'"EST"', b'"PLACES"')
    with pytest.raises(source.SourceError, match="cbp15co.zip of the US Census Bureau has another format"):
        run()


@pytest.mark.parametrize(
    ("code", "sector"), [("312120", "31-33"), ("3344", "31-33"), ("454110", "44-45"), ("491110", "48-49"), ("23", "23")]
)
def test_the_sector_of_an_industry(code, sector):
    assert duckdb.sql(f"SELECT {sql.sector('c')} FROM (SELECT '{code}' AS c)").fetchall() == [(sector,)]


def test_the_first_year_has_limits():
    assert mod.first_year({}) == 2012
    for year in (2011, 2099):
        with pytest.raises(ValueError, match="first_year"):
            mod.first_year({"first_year": year})
