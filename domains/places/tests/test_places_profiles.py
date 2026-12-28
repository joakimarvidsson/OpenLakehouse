"""County profiles on real rows: the Gold tables of the other domains for Delaware, the District of Columbia, Florida,
Vermont and Wyoming since 2014 (the climate since 2011), as they were on 2026-12-27."""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path

import duckdb
import numpy as np
import pyarrow.parquet as pq
import pytest
from openlakehouse_places import pipeline as mod
from openlakehouse_places.figures import FIGURES, NEEDED, PLACES
from pyiceberg.catalog.sql import SqlCatalog

with zipfile.ZipFile(Path(__file__).with_name("gold.zip")) as z:
    TABLES = {name.removesuffix(".parquet"): pq.read_table(io.BytesIO(z.read(name))) for name in z.namelist()}
GOLD, MIAMI, TETON = "lakehouse.gld_places", "12086", "56039"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    def __init__(self, catalog):
        self.catalog, self.params, self.run_id = catalog, {}, f"r{id(self)}"
        self.checks, self.said, self.read = {}, [], []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.sql(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        self.said.append(message)

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[f"{table}: {check}"] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.read = sources


@pytest.fixture
def run(tmp_path):
    catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(*without: str) -> Ctx:
        for name, rows in TABLES.items():
            if name not in without and not catalog.table_exists(name):
                catalog.create_namespace_if_not_exists(name.split(".")[0])
                catalog.create_table(name, rows.schema).append(rows)
        ctx = Ctx(catalog)
        ctx.out = mod.build(ctx)
        assert all(ctx.checks.values()), ctx.checks
        return ctx

    return go


def ask(query: str) -> list[tuple]:
    """The tables of the other domains, without the code of this one."""
    con = duckdb.connect()
    for name, rows in TABLES.items():
        con.register(name.replace(".", "__"), rows)
    return con.sql(query).fetchall()


def value(ctx: Ctx, county: str, figure: str) -> float | None:
    ((found,),) = ctx.rows(f"SELECT {figure} FROM {GOLD}.fct_county_profile WHERE county_code = '{county}'")
    return found


def test_a_profile_has_the_newest_figures_of_the_other_domains(run):
    ctx = run()
    ((people, income),) = ask(
        "SELECT population, income_per_person_usd FROM gld_us_counties__fct_county_year "
        f"WHERE county_code = '{TETON}' AND year = 2025"
    )
    assert value(ctx, TETON, "population") == people and value(ctx, TETON, "income_per_person_usd") == income
    ((net,),) = ask(f"SELECT net_pct FROM gld_moves__fct_county_year WHERE county_code = '{MIAMI}' AND year = 2024")
    assert value(ctx, MIAMI, "moves_net_pct") == pytest.approx(net, abs=0.01)
    ((bad,),) = ask(f"SELECT unhealthy_pct FROM gld_air__fct_county_year WHERE county_code = '{MIAMI}' AND year = 2025")
    assert value(ctx, MIAMI, "unhealthy_air_pct") == pytest.approx(bad, abs=0.01)
    ((care,),) = ask(
        "SELECT per_person_same_price_usd FROM gld_medicare__fct_county_year "
        f"WHERE county_code = '{MIAMI}' AND year = 2024"
    )
    assert value(ctx, MIAMI, "medicare_per_person_usd") == pytest.approx(care)
    assert [(value(ctx, MIAMI, f"{m}_pct"),) for m in ("poor_health", "uninsured")] == ask(
        "SELECT pct FROM gld_health__fct_county_measure "
        f"WHERE county_code = '{MIAMI}' AND measure IN ('poor_health', 'uninsured') ORDER BY measure"
    )
    ((years,),) = ctx.rows(f"SELECT list(DISTINCT year ORDER BY year) FROM {GOLD}.dim_figure")
    assert min(years) >= 2023  # 2026 has air for a part of the year only and is not taken


def test_rates_are_for_each_person_over_some_years(run):
    ctx = run()
    ((deaths, people),) = ask(
        "SELECT (SELECT sum(deaths) FROM gld_roads__fct_county_year WHERE county_code = '12086' "
        "AND year BETWEEN 2020 AND 2024), (SELECT population FROM gld_us_counties__dim_county "
        "WHERE county_code = '12086')"
    )
    assert value(ctx, MIAMI, "road_deaths_per_100k") == pytest.approx(deaths / 5 / people * 100_000)
    ((damage,),) = ask(
        "SELECT sum(damage_usd) FROM gld_hazards__fct_storm_month WHERE place_code = '12086' "
        "AND year(month_end) BETWEEN 2016 AND 2025"
    )
    assert value(ctx, MIAMI, "storm_damage_per_person_usd") == pytest.approx((damage or 0) / people)


def test_pay_and_jobs_of_businesses(run):
    ctx = run()
    ((pay, change),) = ask(
        "SELECT n.payroll_usd / n.employees, 100.0 * n.employees / b.employees - 100 "
        "FROM gld_business__fct_county_year n JOIN gld_business__fct_county_year b USING (county_code) "
        f"WHERE county_code = '{TETON}' AND n.year = 2023 AND b.year = 2018"
    )
    assert value(ctx, TETON, "pay_per_employee_usd") == pytest.approx(pay)
    assert value(ctx, TETON, "jobs_change_5y_pct") == pytest.approx(change)


def test_new_homes_of_five_years_for_the_people_of_today(run):
    ctx = run()
    ((homes, people),) = ask(
        "SELECT sum(homes), any_value(population) FROM gld_homes__fct_county_year "
        f"JOIN gld_us_counties__dim_county USING (county_code) WHERE county_code = '{TETON}' AND year >= 2021"
    )
    assert value(ctx, TETON, "new_homes_per_1k_people") == pytest.approx(1000 * homes / people)


def test_the_columns_say_what_mild_is(run):
    """A small model took every county above 25 degrees for one with a mild summer, also Loving, Texas with 37."""
    table = run().catalog.load_table("gld_places.fct_county_profile").schema()
    assert "below 28 is a mild summer" in table.find_field("july_high_c").doc
    assert "above 3 is a mild winter" in table.find_field("january_low_c").doc
    assert table.find_field("precipitation_mm").doc.endswith(")")


def test_the_climate_is_the_mean_of_ten_years(run):
    ctx = run()
    for figure, column, month in (("july_high_c", "high_c", 7), ("january_low_c", "low_c", 1)):
        ((last, mean),) = ask(
            f"SELECT max(year), avg({column}) FILTER (year > (SELECT max(year) - 10 FROM gld_climate__fct_county_month "
            f"WHERE month(month) = {month})) FROM gld_climate__fct_county_month "
            f"WHERE county_code = '{TETON}' AND month(month) = {month}"
        )
        assert last == 2026 and value(ctx, TETON, figure) == pytest.approx(mean)
        assert value(ctx, MIAMI, figure) > value(ctx, TETON, figure)
    ((rain,),) = ask(
        "SELECT avg(precipitation_mm) FROM gld_climate__fct_county_year "
        f"WHERE county_code = '{MIAMI}' AND year BETWEEN 2016 AND 2025"
    )
    assert value(ctx, MIAMI, "precipitation_mm") == pytest.approx(rain)
    # The year that has not ended does not count, and five years before is the mean of the ten years to then.
    assert ctx.rows(
        f"SELECT year, round(value_5y_before, 6) FROM {GOLD}.fct_county_figure "
        f"WHERE county_code = '{MIAMI}' AND figure = 'precipitation_mm'"
    ) == [
        (2025, round(then, 6))
        for (then,) in ask(
            "SELECT avg(precipitation_mm) FROM gld_climate__fct_county_year "
            f"WHERE county_code = '{MIAMI}' AND year BETWEEN 2011 AND 2020"
        )
    ]


def test_a_county_without_deaths_has_zero_and_one_that_is_not_known_is_empty(run):
    ctx = run()
    quiet = ask(
        "SELECT county_code FROM gld_roads__fct_county_year GROUP BY 1 HAVING max(year) < 2020 AND county_code IN "
        "(SELECT county_code FROM gld_us_counties__dim_county WHERE is_current)"
    )
    for (county,) in quiet:
        assert value(ctx, county, "road_deaths_per_100k") == 0
    never = ctx.rows(f"SELECT county_code FROM {GOLD}.fct_county_profile WHERE unhealthy_air_pct IS NULL")
    measured = {
        c for (c,) in ask("SELECT DISTINCT county_code FROM gld_air__fct_county_year WHERE year = 2025 AND days >= 180")
    }
    assert never and not {c for (c,) in never} & measured


def test_ranks_and_percentiles(run):
    ctx = run()
    rows = ctx.rows(
        f"SELECT value, rank_in_usa, percentile, counties FROM {GOLD}.fct_county_figure "
        "WHERE figure = 'income_per_person_usd' ORDER BY value DESC"
    )
    assert rows[0][1:3] == (1, 100.0) and rows[-1][2] == 0 and len(rows) == rows[0][3]
    assert [r[1] for r in rows] == sorted(r[1] for r in rows)
    ((then,),) = ask(
        "SELECT population FROM gld_us_counties__fct_county_year WHERE county_code = '12086' AND year = 2020"
    )
    assert ctx.rows(
        f"SELECT value_5y_before FROM {GOLD}.fct_county_figure WHERE county_code = '{MIAMI}' AND figure = 'population'"
    ) == [(then,)]


def test_every_table_joins_the_counties_and_figures(run):
    ctx = run()
    for fact, dim, on in (
        ("fct_county_profile", "dim_county", "f.county_code = d.county_code"),
        ("fct_county_figure", "dim_county", "f.county_code = d.county_code"),
        ("fct_county_figure", "dim_figure", "f.figure = d.figure"),
        ("fct_similar_county", "dim_county", "f.similar_county = d.county_code"),
    ):
        assert ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact} f ANTI JOIN {GOLD}.{dim} d ON {on}") == [(0,)]
    for fact, name, key in (
        ("fct_county_profile", "place", "county_code"),
        ("fct_county_figure", "place", "county_code"),
        ("fct_similar_county", "similar_place", "similar_county"),
    ):
        same = f"{GOLD}.{fact} f JOIN {GOLD}.dim_county d ON d.county_code = f.{key} AND d.place = f.{name}"
        assert ctx.rows(f"SELECT count(*) FROM {same}") == ctx.rows(f"SELECT count(*) FROM {GOLD}.{fact}")
    assert ctx.rows(f"SELECT place, round(latitude) FROM {GOLD}.dim_county WHERE county_code = '{TETON}'") == [
        ("Teton, Wyoming", 44.0)
    ]


def test_similar_counties_are_those_with_near_ranks():
    codes = ["a", "b", "c", "d"]
    ranks = np.array(
        [
            [10, 20, 30, 40, 50, 60, np.nan],
            [11, 21, 31, 41, 51, 61, 99],
            [90, 80, 70, 60, 50, 40, 10],
            [10, 20, 30, 40, 50, np.nan, np.nan],  # only five in common
        ],
        dtype=float,
    )
    rows = mod.similar(codes, ranks).to_pylist()
    assert [(r["similar_county"], r["difference"], r["figures"]) for r in rows if r["county_code"] == "a"] == [
        ("b", 1.0, 6),
        ("c", round(float(np.sqrt(np.mean([80**2, 60**2, 40**2, 20**2, 0, 20**2]))), 2), 6),
    ]
    assert not [r for r in rows if "d" in (r["county_code"], r["similar_county"])]


def test_a_domain_that_has_not_run_is_named_and_left_out(run):
    ctx = run("gld_air.fct_county_year", "gld_roads.fct_county_year", PLACES)
    assert ctx.out.message.endswith("without air_medallion, roads_medallion")
    assert "air_medallion, roads_medallion" in ctx.said[0]
    assert value(ctx, MIAMI, "unhealthy_air_pct") is None and value(ctx, MIAMI, "population") > 2_000_000
    assert "gld_air.fct_county_year" not in ctx.read
    assert len(ctx.rows(f"SELECT * FROM {GOLD}.dim_figure")) == len(FIGURES) - 2
    # It is in the profile once its pipeline has run.
    assert value(run(), MIAMI, "unhealthy_air_pct") is not None


def test_without_counties_it_says_what_to_run(run):
    with pytest.raises(ValueError, match="us_counties_medallion first"):
        run(NEEDED)


def test_a_second_run_gives_the_same(run):
    query = f"SELECT * FROM {GOLD}.fct_similar_county ORDER BY 1, 2"
    assert run().rows(query) == run().rows(query)


def test_each_figure_names_a_pipeline_that_makes_its_table():
    from openlakehouse.pipelines.execution import discover_pipelines

    made = {t: name for name, p in discover_pipelines().items() for s in p.steps for t in s.outputs}
    assert {f.table: f.pipeline for f in FIGURES} == {f.table: made[f.table] for f in FIGURES}


def test_best_and_worst_go_by_the_better_end(run):
    rows = run().rows(
        "SELECT a.better, split_part(r.standing, ' ', 1), r.best_rank = 1, r.worst_rank = 1, count(*) "
        f"FROM {GOLD}.fct_county_figure r JOIN {GOLD}.dim_figure a USING (figure) "
        "WHERE r.rank_in_usa = 1 AND r.title = a.title AND r.unit = a.unit GROUP BY ALL"
    )
    assert {r[:4] for r in rows} == {
        ("high", "best", True, False),
        ("low", "worst", False, True),
        (None, "highest", None, None),
    }, rows
