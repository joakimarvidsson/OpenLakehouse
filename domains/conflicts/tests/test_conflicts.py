"""The conflicts pipeline on real rows of the source: some events of eleven countries. ``live.py`` asks the source."""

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
from openlakehouse_conflicts import pipeline as mod
from openlakehouse_conflicts import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/conflicts.zip") as z:
    FILES = {name: z.read(name) for name in z.namelist()}
CHECKED, NOVEMBER, SEPTEMBER = (
    "ged/ged261-csv.zip",
    "candidateged/GEDEvent_v26_0_11.csv",
    "candidateged/GEDEvent_v26_01_26_09.csv",
)
GOLD = "lakehouse.gld_conflicts"


def packed(text: str) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("GEDEvent_v26_1.csv", text)
    return out.getvalue()


def rows_of(name: str) -> list[dict[str, str]]:
    body = FILES[name]
    if name == CHECKED:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            body = z.read(z.namelist()[0])
    return list(csv.DictReader(io.StringIO(body.decode())))


def text_of(rows: list[dict[str, str]]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, rows[0], lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


ROWS = {name: rows_of(name) for name in (CHECKED, NOVEMBER, SEPTEMBER)}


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
        self.files, self.written, self.sent = dict(FILES), "Mon, 21 Dec 2026", []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.removeprefix("/downloads/") or "index.html"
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
    folder = tmp_path_factory.mktemp("conflicts")
    return steps(Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")), Site())


def test_each_event_is_there_once(loaded):
    ids = {r["id"] for rows in ROWS.values() for r in rows}
    ((n, preliminary),) = loaded.rows(f"SELECT count(*), count(*) FILTER (is_preliminary) FROM {GOLD}.fct_event")
    assert n == len(ids) and preliminary == len({r["id"] for f in (NOVEMBER, SEPTEMBER) for r in ROWS[f]})


def test_an_event_in_words(loaded):
    (theirs,) = [r for r in ROWS[CHECKED] if r["best"] == "121848"]
    ((day, country, code, kind, side_b, deaths, low, high),) = loaded.rows(
        "SELECT date_start::VARCHAR, country, country_code, kind, side_b, deaths, deaths_low, deaths_high "
        f"FROM {GOLD}.fct_event WHERE event_id = {theirs['id']}"
    )
    assert (day, country, code, kind, side_b) == ("2022-08-24", "Ethiopia", "ETH", "war with a government", "TPLF")
    assert (deaths, low, high) == (121848, int(theirs["low"]), int(theirs["high"]))


def test_a_party_that_is_not_known_is_said_in_words(run):
    event = ROWS[SEPTEMBER][0] | {"id": "1", "side_a": "XXX475", "side_b": "XXX475", "dyad_name": "XXX475 - XXX475"}
    run.site.files[NOVEMBER] = text_of([*ROWS[NOVEMBER], event]).encode()
    assert run().rows(f"SELECT side_a, parties FROM {GOLD}.fct_event WHERE event_id = 1") == [
        ("Not known", "Not known - Not known")
    ]


def test_a_place_that_is_a_country_of_its_own_today(loaded):
    """UCDP counts Gaza under Israel, and South Sudan before 2011 under Sudan."""
    gaza = [int(r["best"]) for r in ROWS[CHECKED] if r["adm_1"] == "Gaza Strip"]
    assert gaza and loaded.rows(
        f"SELECT country_code, country_at_source, sum(deaths) FROM {GOLD}.fct_event e "
        "WHERE province = 'Gaza Strip' AND NOT is_preliminary GROUP BY ALL"
    ) == [("PSE", "Israel", sum(gaza))]
    assert loaded.rows(
        f"SELECT DISTINCT country_code FROM {GOLD}.fct_event WHERE province = 'Upper Nile state' AND year < 2011"
    ) == [("SSD",)]
    known = {r["theirs"] for r in source.countries()}
    assert {r["theirs"] for r in source.provinces()} <= known


def test_totals_by_country_and_by_parties(loaded):
    theirs = sum(int(r["best"]) for r in ROWS[CHECKED] if r["country"] == "DR Congo (Zaire)" and r["year"] == "2024")
    assert theirs and loaded.rows(
        f"SELECT sum(deaths) FROM {GOLD}.fct_country_year WHERE country = 'DR Congo' AND country_code = 'COD' "
        "AND year = 2024"
    ) == [(theirs,)]
    ((a, b, c, d),) = loaded.rows(
        f"SELECT (SELECT sum(deaths) FROM {GOLD}.fct_event), (SELECT sum(deaths) FROM {GOLD}.fct_country_year), "
        f"(SELECT sum(deaths) FROM {GOLD}.fct_parties_year), (SELECT sum(deaths) FROM {GOLD}.dim_parties)"
    )
    assert a == b == c == d


def test_the_newest_monthly_file_counts(run):
    """The same event in two monthly files, with more deaths in the newer one."""
    event = ROWS[SEPTEMBER][0]
    run.site.files[NOVEMBER] = text_of([*ROWS[NOVEMBER], event | {"best": "77"}]).encode()
    assert run().rows(f"SELECT deaths FROM {GOLD}.fct_event WHERE event_id = {event['id']}") == [(77,)]


def test_a_year_that_is_checked_replaces_its_monthly_events(run):
    """Next summer the large file also has 2026, while the page still links to the monthly files."""
    checked = [r for r in ROWS[SEPTEMBER] if int(r["id"]) % 2] + ROWS[CHECKED]
    run.site.files[CHECKED] = packed(text_of(checked))
    ctx = run()
    assert ctx.rows(f"SELECT count(*), bool_or(is_preliminary) FROM {GOLD}.fct_event") == [(len(checked), False)]


def test_headlines_are_not_stored(loaded):
    names = {f.name for f in loaded.catalog.load_table(mod.RAW).schema().fields}
    assert "best" in names and not [n for n in names if n.startswith("source_")]


def test_a_known_edition_is_not_loaded_again(run):
    run()
    run.site.sent.clear()
    assert run().out[0].message == "no file has changed"
    assert [n for method, n in run.site.sent if method == "GET"] == ["index.html"]
    run.site.written = "Fri, 22 Jan 2027"
    assert run().out[0].rows_out > 0


def test_a_country_without_a_code_stops_the_run(run):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_event")
    run.site.files[NOVEMBER] = FILES[NOVEMBER].replace(b",Ukraine,", b",Atlantis,")
    run.site.written = "later"
    with pytest.raises(DataQualityError, match="Atlantis"):
        run()
    assert Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_event") == before


def test_a_file_with_a_large_part_missing_changes_nothing(run):
    before = run().rows(f"SELECT count(*) FROM {GOLD}.fct_event")
    run.site.files[CHECKED] = packed(text_of(ROWS[CHECKED][: len(ROWS[CHECKED]) // 2]))
    run.site.written = "later"
    with pytest.raises(DataQualityError, match="were there before"):
        run()
    assert Ctx(run.catalog).rows(f"SELECT count(*) FROM {GOLD}.fct_event") == before


@pytest.mark.parametrize(
    ("name", "body", "message"),
    [
        ("index.html", b"<html>Sorry</html>", "has no link"),
        (CHECKED, b"no zip", "has another format"),
        (NOVEMBER, b"id,year\n1,2026\n", "has another format"),
    ],
)
def test_another_format_is_said(run, name, body, message):
    run.site.files[name] = body
    with pytest.raises(source.SourceError, match=message):
        run()
