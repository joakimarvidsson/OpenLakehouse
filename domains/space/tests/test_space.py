"""The space pipeline on real rows of the catalogue GCAT: the first launches, one for each launch site, a few famous
ones, those of two months in 2026, and some of their objects. ``live.py`` reads all of them."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_space import pipeline as mod
from openlakehouse_space import places, source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/space.zip") as z:
    FILES = {name: z.read(name).decode() for name in z.namelist()}
LAUNCHES, OBJECTS, SITES = "launch/launch.tsv", "derived/currentcat.tsv", "tables/sites.tsv"
GOLD = "lakehouse.gld_space"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.warnings = {}, {}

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
        (self.warnings if warn_only else self.checks)[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


class Site:
    """The files of the catalogue, with changes to them."""

    def __init__(self):
        self.files, self.read = dict(FILES), []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/tsv/")[1]
        if path not in self.files:
            return httpx.Response(404, text="gone")
        text = self.files[path]
        headers = {"last-modified": "Mon, 28 Dec 2026" if text == FILES[path] else "Tue, 29 Dec 2026"}
        if request.method == "HEAD":
            return httpx.Response(200, headers=headers)
        self.read.append(path)
        return httpx.Response(200, content=text.encode(), headers=headers)


def _run(catalog, site: Site) -> Ctx:
    ctx = Ctx(catalog)
    ctx.first = mod.ingest(ctx, httpx.MockTransport(site), 0)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    assert all(ctx.checks.values()), ctx.checks
    return ctx


def _catalog(folder) -> SqlCatalog:
    return SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Ctx:
    return _run(_catalog(tmp_path_factory.mktemp("space")), Site())


@pytest.fixture
def make(tmp_path):
    catalog = _catalog(tmp_path)
    return lambda site: _run(catalog, site)


def launch(ctx: Ctx, launch_id: str, columns: str) -> tuple:
    (row,) = ctx.rows(f"SELECT {columns} FROM {GOLD}.fct_launch WHERE launch_id = '{launch_id}'")
    return row


def test_sputnik_was_the_first(built):
    assert launch(built, "1957 ALP", "launched_at, launch_site, site_country, country, country_code, result") == (
        dt.datetime(1957, 10, 4, 19, 28, 34),
        "Baikonur",
        "Kazakhstan",
        "Soviet Union",
        None,
        "success",
    )
    ((first,),) = built.rows(f"SELECT min(launch_date) FROM {GOLD}.fct_launch")
    assert first == dt.date(1957, 10, 4)


def test_a_failure_is_a_failure(built):
    # Vanguard TV3 rose a metre and fell back
    assert launch(built, "1957-F01", "mission, result, is_success") == ("Vanguard TV3", "failure", False)


def test_missiles_and_rockets_that_never_left_the_pad_are_left_out(built):
    codes = [x.split("\t")[26].strip() for x in FILES[LAUNCHES].splitlines()[2:]]
    kept = [c for c in codes if c[0] in "OD" and c[1] in "SFU"]
    assert len(kept) < len([c for c in codes if c[0] in "OD"]) < len(codes)
    assert built.rows(f"SELECT count(*) FROM {GOLD}.fct_launch") == [(len(kept),)]


def test_a_time_that_is_unsure_leaves_the_day(make):
    site = Site()
    assert "1957 Oct  4 1928:34" in FILES[LAUNCHES] and "1957 Nov  3 0230:42" in FILES[LAUNCHES]
    text = FILES[LAUNCHES].replace("1957 Oct  4 1928:34", "1957 Oct  4 1928?")
    site.files[LAUNCHES] = text.replace("1957 Nov  3 0230:42", "1957 Nov")
    ctx = make(site)
    assert launch(ctx, "1957 ALP", "launch_date, launched_at") == (dt.date(1957, 10, 4), None)
    assert launch(ctx, "1957 BET", "year, launch_date, launched_at") == (1957, None, None)


def test_sites_with_several_codes_are_one_place(built):
    sites = {r[0]: r[1:] for r in built.rows(f"SELECT launch_site, country, latitude, longitude FROM {GOLD}.dim_site")}
    assert sites["Baikonur"] == ("Kazakhstan", 46.0, 63.0)
    assert sites["Vandenberg"][0] == "United States" and sites["Kourou"][0] == "French Guiana"
    assert sites["Barents Sea (submarine)"][0] is None
    assert not {"Baykonur", "Pt Arguello", "Wallops I", "Svobodniy"} & set(sites)
    # Codes that stand for others are in the catalogue themselves, and names go to places that are used.
    given = {x.split("\t")[0].strip() for x in FILES[SITES].splitlines()[2:]}
    assert set(places.SAME_SITE.values()) <= given
    assert not set(places.KNOWN_AS) & set(places.SAME_SITE)


def test_chinese_rockets_have_their_english_name(built):
    names = {r[0] for r in built.rows(f"SELECT rocket FROM {GOLD}.dim_rocket")}
    assert any(n.startswith("Long March") for n in names) and not any(n.startswith("Chang") for n in names)


def test_what_is_in_orbit(built):
    ((flying,),) = built.rows(f"SELECT count(*) FROM {GOLD}.fct_object WHERE is_in_orbit AND launch_date IS NOT NULL")
    ((counted,),) = built.rows(f"SELECT sum(in_orbit)::BIGINT FROM {GOLD}.fct_orbit_year WHERE year = 2026")
    assert counted == flying > 100
    # The debris of a satellite that was launched in 1999 and shot at in 2007 counts from 2007.
    rows = dict(built.rows(f"SELECT year, added FROM {GOLD}.fct_orbit_year WHERE kind = 'debris'"))
    assert rows[2007] >= 20 > rows[1999]


def test_a_country_in_one_row(built):
    ((launches, this_year, first, active),) = built.rows(
        "SELECT launches, launches_this_year, first_satellite, active_satellites "
        f"FROM {GOLD}.fct_country WHERE country_code = 'USA'"
    )
    assert launches > this_year > 0 and active > 0
    assert first == dt.date(1958, 2, 1)  # Explorer 1. Vanguard TV3 was before, but did not arrive.
    ((n, unknown),) = built.rows(
        f"SELECT count(*), count(*) FILTER (country = 'Unknown') FROM {GOLD}.fct_country WHERE launches >= 0"
    )
    assert n > 10 and unknown == 0


def test_satellites_have_the_name_of_their_series(built):
    rows = dict(built.rows(f"SELECT name, series FROM {GOLD}.fct_object WHERE kind LIKE 'satellite%'"))
    names = {n: s for n, s in rows.items() if n.startswith("Starlink")}
    assert names and set(names.values()) == {"Starlink"}


def test_every_fact_joins_its_dimensions(built):
    for j in mod.pipeline.joins:
        if j.to.startswith("gld_space.dim_"):
            query = (
                f"SELECT count(*) FROM lakehouse.{j.table} f ANTI JOIN lakehouse.{j.to} d USING ({j.column}) "
                f"WHERE {j.column} IS NOT NULL"
            )
            assert built.rows(query) == [(0,)], j


def test_only_files_that_changed_are_read(make):
    make(Site())
    same = Site()
    assert make(same).first.message == "Nothing changed since the last run" and same.read == []
    changed = Site()
    changed.files[LAUNCHES] = FILES[LAUNCHES].replace("Vanguard TV3", "Vanguard TV-3")
    ctx = make(changed)
    assert changed.read == [LAUNCHES]
    assert launch(ctx, "1957-F01", "mission") == ("Vanguard TV-3",)


def test_a_new_country_gets_the_name_of_the_catalogue(make, monkeypatch):
    monkeypatch.setattr(places, "COUNTRIES", {k: v for k, v in places.COUNTRIES.items() if k != "J"})
    ctx = make(Site())
    assert ("Japan",) in ctx.rows(f"SELECT country FROM {GOLD}.fct_country WHERE country_code IS NULL")
    assert not ctx.warnings["slv_space.object: every country has a name here"]


@pytest.mark.parametrize(
    ("file", "change", "error", "says"),
    [
        (LAUNCHES, lambda t: None, source.SourceError, "did not answer: HTTP 404"),
        (LAUNCHES, lambda t: "<html>moved</html>", source.SourceError, "no table with a date"),
        (LAUNCHES, lambda t: t.replace("LaunchCode", "Code"), source.SourceError, "lacks the columns LaunchCode"),
        (SITES, lambda t: t.rstrip("\n").rsplit("\t", 2)[0], source.SourceError, "has a row with"),
        (SITES, lambda t: "\n".join(t.splitlines()[:2]), source.SourceError, "has no rows"),
        (OBJECTS, lambda t: t + t.splitlines()[5] + "\n", DataQualityError, "1 launches or objects are there twice"),
        (LAUNCHES, lambda t: t.replace("1957 Oct  4 1928:34", "-"), DataQualityError, "1 launches have no year"),
        (OBJECTS, lambda t: t.replace("\tP           \t", "\tQ           \t", 1), DataQualityError, "1 objects are"),
    ],
)
def test_a_file_that_is_wrong_stops_the_run(make, file, change, error, says):
    make(Site())
    site = Site()
    if (text := change(FILES[file])) is None:
        del site.files[file]
    else:
        site.files[file] = text
    with pytest.raises(error, match=re.escape(says)):
        make(site)
