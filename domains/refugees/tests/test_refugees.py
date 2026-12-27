"""The refugees pipeline on real rows of the source: sixteen origins in eleven years. ``live.py`` asks the source."""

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
from openlakehouse_refugees import pipeline as mod
from openlakehouse_refugees import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/refugees.zip") as z:
    FILES = {name: z.read(name) for name in z.namelist()}
GOLD = "lakehouse.gld_refugees"
REFUGEES = "Refugees under UNHCR's mandate"


def text(name: str) -> str:
    with zipfile.ZipFile(io.BytesIO(FILES[name])) as z:
        return z.read(f"{name}.csv").decode()


def packed(name: str, body: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr(f"{name}.csv", body)
    return out.getvalue()


ROWS = {name: list(csv.DictReader(io.StringIO(text(name)))) for name in FILES}


def theirs(name: str, column: str, **where: str) -> int:
    keys = {"year": "Year", "origin": "Country of origin (ISO)", "asylum": "Country of asylum (ISO)"}
    rows = [r for r in ROWS[name] if all(r[keys[k]] == v for k, v in where.items())]
    return sum(int(r[column]) for r in rows if r[column] != "-")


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
    """The service, with changes to its lists."""

    def __init__(self):
        self.files, self.asked = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(dict(request.url.params))
        return httpx.Response(200, content=self.files[request.url.path.removeprefix("/population/v1/").strip("/")])


class Day(dt.date):
    @classmethod
    def today(cls):
        return cls(2026, 12, 27)


def steps(ctx: Ctx, site: Site) -> Ctx:
    ctx.out = [mod.ingest(ctx, httpx.MockTransport(site), wait_s=0), mod.refine(ctx), mod.build_gold(ctx)]
    assert all(ctx.checks.values()), ctx.checks
    return ctx


@pytest.fixture(scope="module", autouse=True)
def december():
    with pytest.MonkeyPatch.context() as m:
        m.setattr(mod.dt, "date", Day)
        yield


@pytest.fixture
def run(tmp_path):
    go = lambda: steps(Ctx(go.catalog), go.site)  # noqa: E731
    go.catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")
    go.site = Site()
    return go


@pytest.fixture(scope="module")
def loaded(tmp_path_factory, december) -> Ctx:
    """One run for the tests that only read."""
    folder = tmp_path_factory.mktemp("refugees")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def test_who_fled_from_where_to_where(loaded):
    ((origin, asylum, refugees, waiting, fled),) = loaded.rows(
        f"SELECT origin, host, refugees, asylum_seekers, people_fled FROM {GOLD}.fct_origin_asylum "
        "WHERE origin_code = 'SYR' AND host_code = 'TUR' AND year = 2025"
    )
    assert (origin, asylum) == ("Syria", "Turkey")
    assert refugees == theirs("population", REFUGEES, origin="SYR", asylum="TUR", year="2025") > 2_000_000
    assert waiting == theirs("population", "Asylum-seekers", origin="SYR", asylum="TUR", year="2025")
    assert fled == refugees + waiting


def test_a_country_that_people_fled_from_and_one_that_hosts_them(loaded):
    ((fled, inside, change, main),) = loaded.rows(
        "SELECT fled_from, displaced_inside, fled_from_change_1y, most_fled_to "
        f"FROM {GOLD}.fct_country_year WHERE country = 'Ukraine' AND year = 2025"
    )
    parts = (REFUGEES, "Asylum-seekers", "Other people in need of international protection")
    now, before = (sum(theirs("population", c, origin="UKR", year=y) for c in parts) for y in ("2025", "2024"))
    assert (fled, change) == (now, now - before) and fled > 5_000_000
    assert inside == theirs("population", "IDPs of concern to UNHCR", origin="UKR", year="2025") > 1_000_000
    assert main == "Germany"
    ((hosted, stateless, origin),) = loaded.rows(
        "SELECT hosted, stateless, most_came_from "
        f"FROM {GOLD}.fct_country_year WHERE country_code = 'BGD' AND year = 2025"
    )
    assert hosted == sum(theirs("population", c, asylum="BGD", year="2025") for c in parts) > 1_000_000
    assert stateless == theirs("population", "Stateless persons", asylum="BGD", year="2025") and origin == "Myanmar"


def test_people_without_a_country_are_kept_apart_and_all_are_counted(loaded):
    rows = loaded.rows(
        f"SELECT DISTINCT origin FROM {GOLD}.fct_origin_asylum WHERE origin_code IS NULL ORDER BY origin"
    )
    assert rows == [("Not known",), ("Stateless",)]
    assert loaded.rows(f"SELECT sum(refugees) FROM {GOLD}.fct_origin_asylum") == [(theirs("population", REFUGEES),)]


def test_requests_for_asylum_and_their_decisions(loaded):
    new = sum(
        int(r["applied"])
        for r in ROWS["asylum-applications"]
        if r["Year"] == "2024" and r["Country of asylum (ISO)"] == "USA" and r["Application type"] in ("N", "NR")
    )
    yes = sum(
        theirs("asylum-decisions", c, asylum="USA", year="2024")
        for c in ("Recognized decisions", "Complementary protection")
    )
    no = theirs("asylum-decisions", "Rejected decisions", asylum="USA", year="2024")
    assert loaded.rows(
        f"SELECT new_applications_here, protection_rate_pct FROM {GOLD}.fct_country_year "
        "WHERE country_code = 'USA' AND year = 2024"
    ) == [(new, round(100 * yes / (yes + no), 1))]
    # Few decisions make no rate, and years without the kind of application have no number.
    assert loaded.rows(
        f"SELECT count(*) FROM {GOLD}.fct_origin_asylum WHERE recognized + other_protection + rejected < 100 "
        "AND protection_rate_pct IS NOT NULL"
    ) == [(0,)]
    assert loaded.rows(f"SELECT count(new_applications) FROM {GOLD}.fct_origin_asylum WHERE year < 2006") == [(0,)]


def test_half_a_year_is_told(loaded):
    assert loaded.rows(
        f"SELECT DISTINCT year, as_of_date::VARCHAR, is_complete FROM {GOLD}.fct_country_year WHERE year > 2024 "
        "ORDER BY 1"
    ) == [(2025, "2025-12-31", True), (2026, "2026-06-30", False)]


@pytest.mark.parametrize(("day", "year"), [((2026, 12, 27), 2025), ((2027, 5, 1), 2025), ((2027, 7, 1), 2026)])
def test_the_last_year_that_is_complete(day, year):
    assert mod.last_complete(dt.date(*day)) == year


def test_a_known_edition_is_not_loaded_again(run):
    run()
    run.site.files["solutions"] = packed("solutions", text("solutions"))  # another zip file with the same rows
    assert run().out[0].message == "no list has changed"
    assert {(p["yearFrom"], p["yearTo"], p["coo_all"]) for p in run.site.asked} == {("1951", "2026", "true")}
    run.site.files["solutions"] = packed("solutions", text("solutions").replace("2018,", "2019,"))
    assert run().out[0].message == "new: solutions"


def test_a_country_that_is_new_stops_the_run(run):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_country_year")
    run.site.files["population"] = packed("population", text("population").replace(",UKR,", ",ATL,"))
    with pytest.raises(DataQualityError, match="ATL"):
        run()
    assert Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_country_year") == before


def test_a_list_with_a_large_part_missing_changes_nothing(run):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_country_year")
    lines = text("population").splitlines(keepends=True)
    run.site.files["population"] = packed("population", "".join(lines[: len(lines) // 4]))
    with pytest.raises(DataQualityError, match="were there before"):
        run()
    assert Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_country_year") == before


@pytest.mark.parametrize(
    "body", [b"no zip", packed("other", "Year\n1951\n"), packed("solutions", "Year,Country\n1951,Austria\n")]
)
def test_another_format_is_said(run, body):
    run.site.files["solutions"] = body
    with pytest.raises(source.SourceError, match="has another format"):
        run()
