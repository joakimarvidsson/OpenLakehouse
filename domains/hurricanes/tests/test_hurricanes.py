"""The hurricanes pipeline on real tracks since 1975, as they were on 2026-12-28. ``live.py`` asks the source."""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_hurricanes import coasts, source
from openlakehouse_hurricanes import pipeline as mod
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/hurricanes.zip") as z:
    FILES = {name: z.read(name).decode() for name in z.namelist()}
ATLANTIC = "hurdat/hurdat2-1851-2025-092326.txt"
PACIFIC = "hurdat/hurdat2-nepac-1949-2025-092926.txt"
ISAIAS = "btk/bal092026.dat"
GOLD = "lakehouse.gld_hurricanes"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog, **params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.warnings = {}, set()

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
        if warn_only and not passed:
            self.warnings.add(check)
        else:
            self.checks[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        pass


def ingest(ctx: Ctx, files: dict[str, str] = FILES, when: dict[str, str] | None = None, asked: list | None = None):
    """The source shows one folder as a table and the other as plain lines."""
    when = when or {}

    def answer(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        path = path[path.index("hurdat/") if "hurdat/" in path else path.index("btk/") :]
        if asked is not None:
            asked.append(path)
        if not path.endswith("/"):
            return httpx.Response(200, text=files[path])
        names = [(n.removeprefix(path), when.get(n, "2026-09-30 18:37")) for n in files if n.startswith(path)]
        if path == "btk/":
            names += [("bal952026.dat", "2026-10-30 02:31"), ("bal102023.dat", "2023-09-01 00:00")]
            lines = "".join(f'<a href="{n}">{n}</a>   {w}  2.8K\n' for n, w in names)
            return httpx.Response(
                200, text=f'<pre><a href="?C=N;O=D">Name</a> <a href="/atcf/">Up</a> -\n{lines}</pre>'
            )
        names.append(("hurdat2-1851-2025-02272026.txt", "2026-03-05 16:03"))
        rows = "".join(f'<tr><td><a href="{n}">{n[:20]}..&gt;</a></td><td>{w}  </td></tr>' for n, w in names)
        return httpx.Response(200, text=f"<table>{rows}</table>")

    return mod.ingest(ctx, httpx.MockTransport(answer), 0)


def _new(folder) -> Ctx:
    return Ctx(SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh"))


@pytest.fixture
def ctx(tmp_path) -> Ctx:
    return _new(tmp_path)


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Ctx:
    ctx = _new(tmp_path_factory.mktemp("hurricanes"))
    ingest(ctx)
    mod.refine(ctx)
    ctx.out = mod.build_gold(ctx)
    assert all(ctx.checks.values()) and not ctx.warnings, (ctx.checks, ctx.warnings)
    return ctx


def given(storm: str) -> list[list[str]]:
    """The lines of a storm in HURDAT2, without the code of the pipeline."""
    lines = (FILES[ATLANTIC] + FILES[PACIFIC]).splitlines()
    first = next(i for i, x in enumerate(lines) if x.startswith(storm))
    return [[v.strip() for v in x.split(",")] for x in lines[first + 1 : first + 1 + int(lines[first].split(",")[2])]]


def test_a_storm_has_its_strength_and_the_places_it_hit(built):
    ((storm, category, knots, mph, kmh, pressure, first, last, energy, places, states, usa),) = built.rows(
        "SELECT storm, category, max_wind_kt, max_wind_mph, max_wind_kmh, min_pressure_hpa, first_day::VARCHAR, "
        f"last_day::VARCHAR, energy, landfall_places, usa_states, usa_category FROM {GOLD}.fct_storm "
        "WHERE storm_id = 'AL122005'"
    )
    track = given("AL122005")
    assert (storm, category, knots) == ("Katrina (2005)", 5, max(int(p[6]) for p in track))
    assert (mph, kmh, pressure) == (175, 280, min(int(p[7]) for p in track))
    assert (first, last) == ("2005-08-23", "2005-08-31")
    assert (places, states, usa) == ("Florida, Louisiana", "Florida, Louisiana", 3)
    squares = [int(p[6]) ** 2 for p in track if p[3] in ("HU", "TS") and p[1] in ("0000", "0600", "1200", "1800")]
    assert energy == pytest.approx(sum(squares) / 10_000) and energy > 19


def test_landfalls_are_the_marks_of_the_source(built):
    marks = [(p[0] + p[1], int(p[6])) for p in given("AL122005") if p[2] == "L"]
    assert marks == built.rows(
        f"SELECT strftime(observed_at, '%Y%m%d%H%M'), wind_kt FROM {GOLD}.fct_landfall WHERE storm_id = 'AL122005' "
        "AND NOT is_worked_out ORDER BY landfall_no"
    )


@pytest.mark.parametrize(
    ("storm", "place", "category"),
    [
        ("Frederic (1979)", "Alabama", 4),
        ("Belle (1976)", "New York", 1),
        ("Iniki (1992)", "Hawaii", 4),
        ("Isaias (2026)", "Florida", 2),
    ],
)
def test_a_landfall_that_the_source_does_not_mark_is_worked_out(built, storm, place, category):
    assert built.rows(
        f"SELECT DISTINCT category, is_worked_out FROM {GOLD}.fct_landfall "
        f"WHERE storm = '{storm}' AND place = '{place}'"
    ) == [(category, True)]


def test_a_storm_over_the_date_line_does_not_hit_the_other_side(built):
    track = given("CP051997")
    assert {p[5][-1] for p in track} == {"W", "E"}
    assert built.rows(
        f"SELECT storm, category, landfall_places, max_wind_mph FROM {GOLD}.fct_storm WHERE storm_id = 'CP051997'"
    ) == [("Paka (1997)", 5, None, 185)]


def test_the_newest_season_comes_from_the_forecasters(built):
    ((name, category, mph, early),) = built.rows(
        f"SELECT name, category, max_wind_mph, is_preliminary FROM {GOLD}.fct_storm WHERE storm_id = 'AL092026'"
    )
    winds = {int(x.split(",")[8]) for x in FILES[ISAIAS].splitlines() if x.split(",")[10].strip() == "HU"}
    assert (name, category, early) == ("Isaias", 3, True) and max(winds) == 105 and mph == 120
    ((points, times),) = built.rows(
        f"SELECT count(*), count(DISTINCT observed_at) FROM {GOLD}.fct_track WHERE storm_id = 'AL092026'"
    )
    assert points == times == len({x.split(",")[2] for x in FILES[ISAIAS].splitlines()})
    assert built.rows(f"SELECT DISTINCT season FROM {GOLD}.fct_storm WHERE is_preliminary") == [(2026,)]


def test_a_season_is_compared_with_the_normal(built):
    ((storms, hurricanes, major, hits, strongest, normal, percent, energy),) = built.rows(
        "SELECT named_storms, hurricanes, major_hurricanes, hurricanes_hit_usa, strongest_storm, normal_named_storms, "
        f"energy_of_normal_pct, energy FROM {GOLD}.fct_season WHERE basin_code = 'AL' AND season = 2005"
    )
    # The numbers of the Center for 2005 and for the normal season: 28, 15 and 7, and 14.4 named storms
    assert (storms, hurricanes, major, strongest) == (28, 15, 7, "Wilma (2005)")
    assert hits == 5 and round(normal, 1) == 14.4 and round(100 * energy / percent) == 123


def test_the_states_that_are_hit(built):
    states = {
        s: rest
        for s, *rest in built.rows(
            f"SELECT state, hurricanes, major_hurricanes, last_hurricane, last_hurricane_day::VARCHAR "
            f"FROM {GOLD}.fct_us_state"
        )
    }
    assert states["Louisiana"][2:] == ["Francine (2024)", "2024-09-11"]
    assert states["Florida"][2] == "Isaias (2026)" and states["Florida"][0] == max(s[0] for s in states.values())
    assert all(major <= n for n, major, *_ in states.values())


def test_every_table_joins_its_dimensions(built):
    for j in mod.pipeline.joins:
        if j.to.startswith("gld_hurricanes"):
            assert built.rows(
                f"SELECT count(*) FROM lakehouse.{j.table} ANTI JOIN lakehouse.{j.to} USING ({j.column})"
            ) == [(0,)]


@pytest.mark.parametrize(
    ("x", "y", "on_land", "near"),
    [
        (-81.4, 28.5, "Florida", "Florida"),  # Orlando
        (-80.0, 26.0, None, "Florida"),  # off the beach, where the first mark of Katrina is
        (-61.7, 16.15, "Guadeloupe", "Guadeloupe"),
        (-66.1, 18.3, "Puerto Rico", "Puerto Rico"),
        (-66.5, 26.9, None, None),  # far out at sea
    ],
)
def test_the_place_of_a_point(x, y, on_land, near):
    names = [place.name if place else None for place in (coasts.ashore(x, y), coasts.nearest(x, y))]
    assert names == [on_land, near]


def test_only_files_that_changed_are_read_again(ctx):
    asked: list[str] = []
    n = ingest(ctx, asked=asked).rows_out
    assert n == ctx.rows("SELECT count(*) FROM lakehouse.brz_hurricanes.track_raw")[0][0]
    assert "btk/bal952026.dat" not in asked and "btk/bal102023.dat" not in asked
    assert "hurdat/hurdat2-1851-2025-02272026.txt" not in asked  # an older one of the same seasons
    assert ingest(ctx).rows_out == 0
    asked.clear()
    longer = FILES | {ISAIAS: FILES[ISAIAS] + FILES[ISAIAS].splitlines(True)[-1].replace("20261011", "20261031")}
    ingest(ctx, longer, {ISAIAS: "2026-10-31 02:31"}, asked)
    assert asked == ["hurdat/", "btk/", ISAIAS]
    # In spring the Center puts the season into HURDAT2, and takes the files of the forecasters away.
    ingest(ctx, {k: v for k, v in FILES.items() if k != ISAIAS})
    assert ctx.rows("SELECT count(*) FROM lakehouse.brz_hurricanes.track_raw WHERE storm_id = 'AL092026'") == [(0,)]


@pytest.mark.parametrize(
    ("old", "new", "problem"),
    [
        ("20050829, 1110, L, HU, 29.3N", "20050829, 1110, L, HU, 99.3N", "1 places have no time or are not on Earth"),
        ("20050829, 1110, L", "20050829, 1445, L", "1 are there twice"),
        ("20050829, 1110, L, HU, 29.3N,  89.6W, 110", "20050829, 1110, L, HU, 29.3N,  89.6W, 999", "impossible wind"),
    ],
)
def test_wrong_places_stop_the_run(ctx, old, new, problem):
    assert old in FILES[ATLANTIC]
    ingest(ctx, FILES | {ATLANTIC: FILES[ATLANTIC].replace(old, new)})
    with pytest.raises(DataQualityError, match=problem):
        mod.refine(ctx)


@pytest.mark.parametrize(
    ("files", "problem"),
    [
        (FILES | {ATLANTIC: FILES[ATLANTIC][:-200]}, "another form"),
        (FILES | {ATLANTIC: "<html>"}, "should be the first of a storm"),
        (FILES | {ISAIAS: ""}, "it is empty"),
        (FILES | {ISAIAS: "AL, 09, 2026100400, , BEST, 0, north, 663W, 30, 1012, DB"}, "is no place of a storm"),
        ({k: v for k, v in FILES.items() if k != PACIFIC}, "no HURDAT2 for both oceans"),
    ],
)
def test_a_source_in_another_form_is_told(ctx, files, problem):
    with pytest.raises(source.SourceError, match=problem):
        ingest(ctx, files)


def test_the_shapes_are_there_once():
    names = [(s.place.country_code, s.place.name) for s in coasts._shapes()]
    assert {"Florida", "Cuba", "Mexico", "Bermuda", "Puerto Rico"} <= {n for _, n in names}
    assert ("USA", "Florida") in names and not any(n == "United States of America" for _, n in names)
