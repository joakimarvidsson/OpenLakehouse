"""The electricity pipeline on Ember's own rows of ten countries and groups: years since 2015 and months since 2023
(values unchanged, CC BY 4.0). ``live.py`` asks Ember itself."""

from __future__ import annotations

import datetime as dt
import re
import zipfile
from pathlib import Path

import duckdb
import httpx
import pytest
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_electricity import pipeline as mod
from openlakehouse_electricity import source
from openlakehouse_electricity.sources import SOURCES
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).parents[3] / "infra/compose/fixtures/ember_electricity.zip") as z:
    FILES = {k: z.read(name).decode() for k, name in source.FILES.items()}
GOLD = "lakehouse.gld_electricity"
FACTS = f"SELECT * FROM {GOLD}.fct_source_year ORDER BY ALL"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "electricity_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges, self.logs = {}, [], []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        self.logs.append(message)

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


@pytest.fixture
def run(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(files=FILES):
        names = {name: k for k, name in source.FILES.items()}

        def answer(r: httpx.Request) -> httpx.Response:
            return httpx.Response(200, content=files[names[r.url.path.rsplit("/", 1)[1]]].encode())

        ctx = Ctx(cat, {})
        first, *others = mod.pipeline.steps
        ctx.out = [first.fn(ctx, httpx.MockTransport(answer), 0), *(s.fn(ctx) for s in others)]
        return ctx

    go.catalog = cat
    return go


def edited(old: str, new: str, frequency: str = "year", count: int = 1):
    """The files with a part of one row changed, as in a newer edition."""
    assert FILES[frequency].count(old) >= 1, old
    return {**FILES, frequency: FILES[frequency].replace(old, new, count)}


def row(area: str, period: str, name: str, frequency: str = "year") -> str:
    (found,) = [
        line
        for line in FILES[frequency].splitlines()
        if line.startswith(f"{area},") and f",{period}," in line and f",{name}," in line
    ]
    return found


def with_value(value: str, area="Sweden", period="2025", name="Wind", frequency="year"):
    old = row(area, period, name, frequency)
    cells = old.split(",")
    at = FILES[frequency].splitlines()[0].split(",").index("Generation (TWh)")
    return edited(old, ",".join([*cells[:at], value, *cells[at + 1 :]]), frequency)


def test_figures_are_what_ember_says(run):
    ctx = run()
    assert ctx.rows(
        "SELECT generation_twh, demand_twh, net_imports_twh, wind_twh, nuclear_twh, clean_pct, renewable_pct, "
        f"solar_wind_pct, fossil_pct, co2_g_per_kwh FROM {GOLD}.fct_country_year "
        "WHERE country_code = 'SWE' AND year = 2025"
    ) == [(170.298, 136.598, -33.7, 38.89, 46.654, 98.74, 71.35, 25.45, 1.26, 35.6)]
    assert ctx.rows(
        f"SELECT generation_twh, share_pct, capacity_gw FROM {GOLD}.fct_source_year JOIN {GOLD}.dim_source "
        "USING (source_key) WHERE country_code = 'WLD' AND year = 2025 AND source_name = 'Solar'"
    ) == [(2874.746, 8.988, 2391.47)]
    assert ctx.rows(
        f"SELECT generation_twh, demand_twh FROM {GOLD}.fct_country_month "
        "WHERE country_code = 'SWE' AND month = '2026-11-01'"
    ) == [(14.028, 11.871)]
    assert all(ctx.checks.values()), ctx.checks
    assert ctx.rows("SELECT count(*) FROM lakehouse.slv_electricity.rejects") == [(0,)]


@pytest.mark.parametrize("frequency", ["year", "month"])
def test_our_shares_are_those_of_ember(run, frequency):
    """Ember also delivers shares and the greenhouse gases of each kWh. We calculate them again: they have to agree."""
    ctx = run()
    con = duckdb.connect()
    facts = f"{GOLD}.fct_country_{frequency}"
    con.register("ours", ctx.sql(f"SELECT * FROM {facts} JOIN {GOLD}.dim_country USING (country_code)"))
    path = Path(run.catalog.properties["warehouse"].removeprefix("file://")).parent / "ember.csv"
    path.write_text(FILES[frequency])
    period = "o.year = e.Year" if frequency == "year" else "o.month = e.Date"
    ((n, share, sun, co2),) = con.sql(
        f"""SELECT count(*),
            max(abs(o.clean_pct - e."Share of generation (%)")) FILTER (e."Electricity source" = 'Clean'),
            max(abs(o.solar_wind_pct - e."Share of generation (%)")) FILTER (e."Electricity source" = 'Wind and solar'),
            max(abs(o.co2_g_per_kwh / e."Emissions intensity (gCO2e/kWh)" - 1))
                FILTER (e."Electricity source" = 'Total generation')
            FROM ours o JOIN read_csv('{path}') e ON o.country_name = e.Area AND {period}"""
    ).fetchall()
    assert n > 1500 and share < 0.3 and sun < 0.3 and co2 < 0.02


def test_the_location_dimension_joins_to_every_fact(run):
    ctx = run()
    assert ctx.rows(
        "SELECT country_code, country_name, is_group, continent, is_eu_member, is_g20_member, last_year, last_month "
        f"FROM {GOLD}.dim_country WHERE country_code IN ('EUU', 'SWE', 'WLD', 'XKX') ORDER BY 1"
    ) == [
        ("EUU", "EU", True, None, False, True, 2025, dt.date(2026, 11, 1)),
        ("SWE", "Sweden", False, "Europe", True, False, 2025, dt.date(2026, 11, 1)),
        ("WLD", "World", True, None, False, False, 2025, dt.date(2026, 10, 1)),
        ("XKX", "Kosovo", False, "Europe", False, False, 2025, dt.date(2026, 9, 1)),
    ]
    for fact in ("fct_source_year", "fct_source_month", "fct_country_year", "fct_country_month"):
        by_source = f"JOIN {GOLD}.dim_source USING (source_key)" if "source" in fact else ""
        ((facts,),) = ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact}")
        assert facts > 90 and ctx.rows(
            f"SELECT count(*) FROM {GOLD}.{fact} JOIN {GOLD}.dim_country USING (country_code) {by_source}"
        ) == [(facts,)]


def test_changes_are_to_the_same_period_a_year_before(run):
    ctx = run()
    for fact, period, now, before in (
        ("fct_source_year", "year", "2025", "2024"),
        ("fct_source_month", "month", "'2026-10-01'", "'2025-10-01'"),
    ):
        ((change, value, old),) = ctx.rows(
            f"SELECT a.change_1y_twh, a.generation_twh, b.generation_twh AS old FROM {GOLD}.{fact} a "
            f"JOIN {GOLD}.{fact} b USING (country_code, source_key) WHERE country_code = 'WLD' "
            f"AND source_key = 'solar' AND a.{period} = {now} AND b.{period} = {before}"
        )
        assert value > old > 0 and change == pytest.approx(value - old, abs=0.002)
    assert ctx.rows(f"SELECT count(change_1y_twh) FROM {GOLD}.fct_source_year WHERE year = 2015") == [(0,)]


def test_an_edition_is_stored_once_and_a_newer_one_replaces_values(run):
    first = run()
    count = "SELECT frequency, count(*) FROM lakehouse.brz_electricity.generation_raw GROUP BY 1 ORDER BY 1"
    stored = first.rows(count)
    again = run()
    assert again.out[0].message == "these editions are loaded already" and again.rows(FACTS) == first.rows(FACTS)
    assert again.rows(count) == stored

    newer = run(with_value("38.9"))
    assert newer.out[0].message.endswith("by year")
    assert [n for _, n in newer.rows(count)] == [stored[0][1], 2 * stored[1][1]]  # only the file that changed
    wind = f"FROM {GOLD}.fct_source_year WHERE country_code = 'SWE' AND source_key = 'wind' AND year = 2025"
    assert newer.rows(f"SELECT generation_twh {wind}") == [(38.9,)]
    assert len(newer.rows(FACTS)) == len(first.rows(FACTS))


@pytest.mark.parametrize(
    "files, reason",
    [
        (with_value("many"), "not a number"),
        (with_value("-99"), "impossible value"),
        (
            edited(row("Sweden", "2025", "Wind"), row("Sweden", "2025", "Wind").replace(",Wind,", ",Fusion,")),
            "unknown source",
        ),
        (
            edited(row("Sweden", "2025", "Wind"), row("Sweden", "2025", "Wind").replace(",2025,", ",soon,")),
            "unreadable period",
        ),
        (edited(row("Sweden", "2025", "Wind"), row("Sweden", "2025", "Wind").replace(",SWE,", ",,")), "no ISO code"),
    ],
)
def test_bad_rows_are_set_aside(run, files, reason):
    ctx = run(files)
    ((area, frequency, found),) = ctx.rows("SELECT area, frequency, reason FROM lakehouse.slv_electricity.rejects")
    assert (area, frequency, found) == ("Sweden", "year", reason)


def test_sources_that_do_not_add_up_stop_the_run(run):
    before = run().rows(FACTS)
    text = FILES["month"]
    for month in range(1, 12):  # the wind of Sweden is lost for most of a year, and of China too
        for area in ("Sweden", "China", "India", "Germany", "France"):
            period = f"2025-{month:02}-01"
            old = row(area, period, "Wind", "month")
            text = text.replace(old + "\n", "").replace(old + "\r\n", "")
    with pytest.raises(DataQualityError, match="do not fit together"):
        run({**FILES, "month": text})
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_a_run_that_fails_leaves_gold_alone(run):
    before = run().rows(FACTS)
    lines = FILES["year"].splitlines(keepends=True)
    with pytest.raises(DataQualityError, match="broke a rule"):
        run({**FILES, "year": lines[0] + "".join(x.replace(",20", ",x", 1) for x in lines[1:])})
    with pytest.raises(DataQualityError, match="by year has no rows"):
        run({**FILES, "year": lines[0]})
    assert Ctx(run.catalog, {}).rows(FACTS) == before


def test_an_unknown_format_is_an_error():
    for text in ("<html>maintenance</html>", "Area,Year\nSweden,2025\n", ""):
        with pytest.raises(source.SourceError, match="by year"):
            source.read(text.encode(), "year")


def test_sources_are_unique_and_in_three_groups():
    assert len({s.source_key for s in SOURCES}) == len(SOURCES) == 9
    assert {s.source_group for s in SOURCES} == {"Renewable", "Nuclear", "Fossil"}
    assert [s.source_key for s in SOURCES if not s.is_clean] == ["gas", "coal", "other_fossil"]
