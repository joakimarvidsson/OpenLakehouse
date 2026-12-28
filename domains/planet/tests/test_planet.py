"""The planet pipeline on the files of the sources as they were on 2026-12-28. ``live.py`` asks the sources."""

from __future__ import annotations

import re
import statistics
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_planet import pipeline as mod
from openlakehouse_planet import source
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/planet.zip") as z:
    FILES = {name: z.read(name).decode() for name in z.namelist()}
GOLD = "lakehouse.gld_planet"
GLOBE = next(name for name in FILES if "land_ocean.90S.90N" in name)
MAUNA_LOA = "gases/co2/co2_mm_mlo.csv"
SEPTEMBER = "ice/north/monthly/data/N_09_extent_v4.0.csv"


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
    """The folders and files of the four sources, with changes to them."""

    def __init__(self):
        self.files = dict(FILES)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/planet/")
        if path in self.files:
            return httpx.Response(200, text=self.files[path])
        inside = sorted({n[len(path) :].split("/")[0] for n in self.files if n.startswith(path)})
        line = '<tr><td><a href="{0}">{0}</a></td> <td align="right">2026-12-08 17:08</td></tr>'
        return httpx.Response(200 if inside else 404, text="".join(line.format(n) for n in inside))


@pytest.fixture
def make(tmp_path, monkeypatch):
    from openlakehouse.config import get_settings

    for name, folder in (
        ("GLOBAL_TEMPERATURE", "temperature"),
        ("GASES", "gases"),
        ("SEA_ICE", "ice"),
        ("SEA_LEVEL", "sea_level"),
    ):
        monkeypatch.setenv(f"OLH_{name}_URL", f"http://site/planet/{folder}")
    get_settings.cache_clear()
    catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(site: Site) -> Ctx:
        ctx = Ctx(catalog)
        ctx.first = mod.ingest(ctx, httpx.MockTransport(site), 0)
        mod.refine(ctx)
        ctx.out = mod.build_gold(ctx)
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    yield go
    get_settings.cache_clear()


@pytest.fixture
def built(make) -> Ctx:
    return make(Site())


def temperatures(name: str) -> dict[tuple[int, int], float]:
    return {(int(y), int(m)): float(v) for y, m, v, *_ in (x.split() for x in FILES[name].splitlines())}


def figures(name: str) -> list[list[str]]:
    return [[c.strip() for c in x.split(",")] for x in FILES[name].splitlines() if re.match(r"\s*\d", x)]


def test_the_zero_is_the_mean_of_1850_to_1900(built):
    given = temperatures(GLOBE)
    zero = {m: statistics.mean(given[(y, m)] for y in range(1850, 1901)) for m in range(1, 13)}
    for year in (1850, 1976, 2024):
        warmer = statistics.mean(given[(year, m)] - zero[m] for m in zero)
        ((found, rank),) = built.rows(
            f"SELECT warmer_than_1850_1900_c, warmest_rank FROM {GOLD}.fct_year WHERE year = {year}"
        )
        assert found == pytest.approx(warmer, abs=0.0051)
        assert (rank == 1) is (year == 2024)
    ((mean,),) = built.rows(
        f"SELECT avg(warmer_than_1850_1900_c) FROM {GOLD}.fct_year WHERE year BETWEEN 1850 AND 1900"
    )
    assert mean == pytest.approx(0, abs=0.01)


def test_a_year_that_is_not_over_has_no_rank_and_no_mean(built):
    rows = built.rows(
        f"SELECT is_whole, months, warmest_rank, mean_10y_c, co2_ppm FROM {GOLD}.fct_year WHERE year = 2026"
    )
    assert rows == [(False, 11, None, None, None)]
    ((n,),) = built.rows(
        f"SELECT count(*) FROM {GOLD}.fct_temperature_year WHERE is_whole <> (warmest_rank IS NOT NULL)"
    )
    assert n == 0


def test_gases_are_as_delivered_with_the_change_of_ten_years(built):
    given = {(int(r[0]), int(r[1])): float(r[3]) for r in figures(MAUNA_LOA)}
    ((amount, change, unit),) = built.rows(
        f"SELECT amount, change_10y, unit FROM {GOLD}.fct_gas_month "
        "WHERE gas = 'CO2' AND zone_code = 'mauna_loa' AND month = DATE '2026-11-01'"
    )
    assert amount == given[(2026, 11)] and change == pytest.approx(amount - given[(2016, 11)]) and unit == "ppm"
    ((mean,),) = built.rows(f"SELECT co2_ppm FROM {GOLD}.fct_year WHERE year = 2025")
    assert mean == pytest.approx(statistics.mean(given[(2025, m)] for m in range(1, 13)), abs=0.0051)


def test_ice_without_a_reading_is_left_out(built):
    given = {int(r[0]): float(r[4]) for r in figures(SEPTEMBER)}
    least = min(given, key=given.get)
    rows = built.rows(
        f"SELECT year, extent_million_km2 FROM {GOLD}.fct_sea_ice_month "
        "WHERE sea = 'Arctic' AND month(month) = 9 AND smallest_rank = 1"
    )
    assert rows == [(least, given[least])] == [(2012, given[2012])]
    ((least_ever, gap),) = built.rows(
        f"SELECT min(extent_million_km2), count(*) FILTER (month = DATE '1988-01-01') FROM {GOLD}.fct_sea_ice_month"
    )
    assert least_ever > 0 and gap == 0  # the source has -9999 there


def test_the_level_of_the_oceans_starts_at_1993(built):
    ((mean, last),) = built.rows(
        "SELECT avg(rise_since_1993_mm) FILTER (year = 1993), arg_max(rise_since_1993_mm, month) "
        f"FROM {GOLD}.fct_sea_level_month"
    )
    assert mean == pytest.approx(0, abs=0.05) and 80 < last < 130


def test_every_fact_joins_its_zone_and_has_its_name(built):
    for j in mod.pipeline.joins:
        assert built.rows(
            f"SELECT count(*) FROM lakehouse.{j.table} f ANTI JOIN {GOLD}.dim_zone z USING (zone_code)"
        ) == [(0,)]
    ((low, high, degrees),) = built.rows(
        f"SELECT min(latitude_from), max(latitude_to), sum(latitude_to - latitude_from) FROM {GOLD}.dim_zone "
        "WHERE kind = 'belt'"
    )
    assert (low, high, degrees) == (-90, 90, 180)


def test_nothing_changes_when_no_line_is_new(make, built):
    before = built.catalog.load_table(mod.RAW).current_snapshot().snapshot_id
    again = make(Site())
    assert again.first.rows_out == 0 and again.first.message.startswith("0 of ")
    assert again.catalog.load_table(mod.RAW).current_snapshot().snapshot_id == before


def test_a_corrected_month_takes_the_place_of_the_old_one(make, built):
    site = Site()
    site.files[MAUNA_LOA] = site.files[MAUNA_LOA].replace("2026,11,2026.8750,429.18", "2026,11,2026.8750,429.99")
    ctx = make(site)
    assert ctx.first.rows_out == 1
    assert ctx.rows(
        f"SELECT amount FROM {GOLD}.fct_gas_month WHERE zone_code = 'mauna_loa' AND month = DATE '2026-11-01'"
    ) == [(429.99,)]


def test_the_newest_version_counts(make):
    site = Site()
    old = {n.replace("v6.1/", "v6/"): "1850 1 9.9" for n in FILES if n.startswith("temperature/")}
    site.files |= old | {"ice/north/monthly/data/N_09_extent_v3.0.csv": "1979, 9, x, N, 1.0, 1.0"}
    assert make(site).out.message == "2025 was 1.29 °C warmer than 1850 to 1900"


@pytest.mark.parametrize(
    ("change", "error", "says"),
    [
        (lambda f: f.pop(GLOBE), source.SourceError, "land_ocean', 'globe'"),
        (lambda f: f.pop(SEPTEMBER), source.SourceError, "11 of 12 months for the north"),
        (lambda f: f.update({MAUNA_LOA: "<html>moved</html>"}), source.SourceError, "co2_mm_mlo.csv at site has no"),
        (
            lambda f: f.update({GLOBE: re.sub(r"(?m)^20[01]\d .*\n", "", f[GLOBE])}),
            DataQualityError,
            "lacks 240 months",
        ),
        (
            lambda f: f.update({GLOBE: next(v for k, v in f.items() if "land_ocean.60N.90N" in k)}),
            DataQualityError,
            "do not fit to those of the halves",
        ),
    ],
)
def test_a_file_that_lacks_something_stops_the_run(make, built, change, error, says):
    site = Site()
    change(site.files)
    before = built.rows(f"SELECT count(*) FROM {GOLD}.fct_year")
    with pytest.raises(error, match=re.escape(says)):
        make(site)
    assert built.rows(f"SELECT count(*) FROM {GOLD}.fct_year") == before
