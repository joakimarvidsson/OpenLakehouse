"""The pipeline of nonprofits on real rows of the source: those above a billion of revenue, a quarter of those of
Vermont, Wyoming and the District of Columbia, and some of the others. ``live.py`` asks the source."""

from __future__ import annotations

import csv
import io
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_nonprofits import pipeline as mod
from openlakehouse_nonprofits import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/us_nonprofits.zip") as z:
    FILES = {name: z.read(name) for name in z.namelist()}
ROWS = [r for body in FILES.values() for r in csv.DictReader(io.StringIO(body.decode()))]
GOLD, KAISER = "lakehouse.gld_nonprofits", "KAISER FOUNDATION HEALTH PLAN INC"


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
    """The site, with changes to its files."""

    def __init__(self):
        self.files, self.written, self.sent = dict(FILES), "Mon, 07 Dec 2026", []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[1]
        self.sent.append((request.method, name))
        return httpx.Response(200, content=self.files[name], headers={"Last-Modified": self.written})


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
    folder = tmp_path_factory.mktemp("nonprofits")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def test_from_download_to_gold(loaded):
    ctx = loaded
    (their,) = [r for r in ROWS if r["NAME"] == KAISER]
    ((state, field, activity, kind, deductible, year, ends, revenue, assets),) = ctx.rows(
        "SELECT state_code, field, activity, kind, gifts_are_deductible, recognized_year, tax_year_end::VARCHAR, "
        f"revenue_usd, assets_usd FROM {GOLD}.fct_organization WHERE name = '{KAISER}'"
    )
    assert (state, field) == ("CA", "Health Care") and activity.startswith("Group Health Practice")
    assert kind == "Charity, church, school or foundation" and deductible is True
    assert (year, ends) == (int(their["RULING"][:4]), "2025-12-31") and their["TAX_PERIOD"] == "202512"
    assert (revenue, assets) == (int(their["REVENUE_AMT"]), int(their["ASSET_AMT"]))
    assert ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_organization") == [(len(ROWS),)]


def test_persons_and_streets_are_never_stored(loaded):
    """The test data has these columns empty as well."""
    ctx = loaded
    for table in (
        "brz_nonprofits.organizations_raw",
        "slv_nonprofits.organizations",
        "gld_nonprofits.fct_organization",
    ):
        columns = {f.name for f in ctx.catalog.load_table(table).schema().fields}
        assert not columns & {*source.PRIVATE, "street", "ico", "address", "contact"}
    assert set(source.COLUMNS) == {c.lower() for c in ROWS[0]} - set(source.PRIVATE)
    assert not any(r["ICO"] or r["STREET"] for r in ROWS)


def test_a_number_that_is_not_told_is_empty(loaded):
    empty = sum(not r["REVENUE_AMT"] for r in ROWS)
    zero = sum(r["REVENUE_AMT"] == "0" for r in ROWS)
    assert empty and zero
    assert loaded.rows(
        f"SELECT count(*) FILTER (revenue_usd IS NULL), count(*) FILTER (revenue_usd = 0) FROM {GOLD}.fct_organization"
    ) == [(empty, zero)]


def test_each_has_a_field(loaded):
    """A code that the guide of the IRS does not have still tells the field by its letter."""
    ctx = loaded
    known = {a["activity_code"]: a for a in source.activities()}
    assert len([c for c in known if len(c) == 1]) == 26 and known["B43"]["activity"].startswith("University")
    (odd, *_) = [r for r in ROWS if r["NTEE_CD"][:1] in known and r["NTEE_CD"][:3] not in known]
    fields = dict(ctx.rows(f"SELECT ein, activity_code || ' ' || field FROM {GOLD}.fct_organization"))
    letter = odd["NTEE_CD"][0]
    assert fields[odd["EIN"]] == f"{letter} {known[letter]['field']}"
    nothing = next(r for r in ROWS if not r["NTEE_CD"])
    assert fields[nothing["EIN"]] == "Z Not told"


def test_totals_by_state_and_field(loaded):
    ctx = loaded
    vermont = [r for r in ROWS if r["STATE"] == "VT"]
    ((n, revenue),) = ctx.rows(
        f"SELECT sum(organizations), sum(revenue_usd) FROM {GOLD}.fct_state_field WHERE state_code = 'VT'"
    )
    assert (n, revenue) == (len(vermont), sum(int(r["REVENUE_AMT"] or 0) for r in vermont))
    # Islands and other countries are in the list, and not a state.
    ((places,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.fct_organization WHERE state_code IS NULL")
    assert places == sum(
        r["STATE"] in ("", "PR", "VI", "GU", "MP", "AS", "AP", "AE", "AA", "FM", "MH", "PW") for r in ROWS
    )
    ((years,),) = ctx.rows(f"SELECT sum(organizations) FROM {GOLD}.fct_field_year")
    assert years == sum(r["RULING"][:4] >= "1950" for r in ROWS)


def test_kinds_of_charities(loaded):
    kinds = dict(loaded.rows(f"SELECT ein, charity_type FROM {GOLD}.fct_organization"))
    for wanted, subsection, foundation in (
        ("church", "03", "10"),
        ("private foundation", "03", "04"),
        ("school", "03", "11"),
        ("no charity", "05", "00"),
    ):
        (first, *_) = [r for r in ROWS if (r["SUBSECTION"], r["FOUNDATION"]) == (subsection, foundation)]
        assert kinds[first["EIN"]] == wanted


def test_a_list_is_loaded_once_and_again_when_it_is_new(run):
    first = run()
    assert first.out[0].message == f"{len(ROWS)} organizations"
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed"
    assert run.site.sent == [("HEAD", name) for name in source.FILES]
    run.site.written = "Mon, 11 Jan 2027"
    head, *rows = run.site.files["eo4.csv"].splitlines(keepends=True)
    run.site.files["eo4.csv"] = head + b"".join(rows[1:])  # one organization ended
    assert run().rows(f"SELECT count(*) FROM {GOLD}.fct_organization") == [(len(ROWS) - 1,)]


def test_a_list_that_lost_a_part_or_has_one_twice_stops_the_run(run):
    run()
    run.site.written = "Mon, 11 Jan 2027"
    run.site.files["eo2.csv"] = b"".join(FILES["eo2.csv"].splitlines(keepends=True)[:100])
    with pytest.raises(DataQualityError, match="were there before"):
        run()
    run.site.written = "Tue, 12 Jan 2027"
    run.site.files["eo2.csv"] = FILES["eo2.csv"] + FILES["eo2.csv"].splitlines(keepends=True)[1]
    with pytest.raises(DataQualityError, match="1 of them twice"):
        run()
    assert Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_organization") == [(len(ROWS),)]


def test_another_format_says_so(run):
    run.site.files["eo3.csv"] = FILES["eo3.csv"].replace(b"REVENUE_AMT", b"REVENUE", 1)
    with pytest.raises(source.SourceError, match="eo3.csv of the Internal Revenue Service has another format"):
        run()
