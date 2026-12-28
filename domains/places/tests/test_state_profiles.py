"""State profiles on real rows: the Gold tables of the other domains for every US state, as they were on 2026-12-28,
with the columns that are needed. The damage of storms is added up by state and month."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
import pytest
from openlakehouse_places import states as mod
from openlakehouse_places.state_figures import FIGURES, NEEDED, TABLES
from pyiceberg.catalog.sql import SqlCatalog
from test_places_profiles import Ctx

with zipfile.ZipFile(Path(__file__).with_name("states_gold.zip")) as z:
    ROWS = {name.removesuffix(".parquet"): pq.read_table(io.BytesIO(z.read(name))) for name in z.namelist()}
GOLD = "lakehouse.gld_state_profiles"


def _build(folder, *without: str) -> Ctx:
    catalog = SqlCatalog("t", uri=f"sqlite:///{folder}/c.db", warehouse=f"file://{folder}/wh")
    for name, rows in ROWS.items():
        if name not in without:
            catalog.create_namespace_if_not_exists(name.split(".")[0])
            catalog.create_table(name, rows.schema).append(rows)
    ctx = Ctx(catalog)
    ctx.out = mod.build(ctx)
    assert all(ctx.checks.values()), ctx.checks
    return ctx


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Ctx:
    return _build(tmp_path_factory.mktemp("states"))


def ask(query: str) -> list[tuple]:
    """The tables of the other domains, without the code of this one."""
    con = duckdb.connect()
    for name, rows in ROWS.items():
        con.register(name.replace(".", "__"), rows)
    return con.sql(query).fetchall()


def value(ctx: Ctx, state: str, figure: str) -> float | None:
    ((v,),) = ctx.rows(f"SELECT {figure} FROM {GOLD}.fct_state_profile WHERE state_code = '{state}'")
    return v


def test_a_profile_has_the_newest_figures_of_the_other_domains(built):
    assert built.out.message == f"51 states with {len(FIGURES)} figures"
    texas = "WHERE state_code = 'TX'"
    for figure, query in {
        "population": f"SELECT arg_max(population, year) FROM gld_us_counties__fct_state_year {texas}",
        "rent_usd": f"SELECT arg_max(rent_usd, year) FROM gld_households__fct_state_year {texas}",
        "moves_net_pct": f"SELECT arg_max(net_pct, year) FROM gld_moves__fct_state_year {texas}",
        "obesity_pct": f"SELECT pct FROM gld_health__fct_state_measure {texas} AND measure = 'obesity'",
        "homicides_per_100k": "SELECT arg_max(adjusted_rate, quarter_end) FROM gld_health__fct_state_death_rate "
        f"{texas} AND cause = 'Homicide'",
        "medicare_per_person_usd": "SELECT arg_max(per_person_same_price_usd, year) FROM gld_medicare__fct_state_year "
        f"{texas} AND age_group = 'All'",
        "temperature_c": f"SELECT avg(temperature_c) FROM gld_climate__fct_state_year {texas} "
        "AND year BETWEEN 2016 AND 2025",
    }.items():
        assert value(built, "TX", figure) == pytest.approx(ask(query)[0][0]), figure


def test_figures_for_each_person_use_the_sum_of_some_years(built):
    for state in ("MS", "WY"):
        for figure, table, column, first, last, times in (
            ("road_deaths_per_100k", "gld_roads__fct_state_year", "deaths", 2020, 2024, 20_000),
            ("new_homes_per_1k_people", "gld_homes__fct_state_year", "homes", 2021, 2025, 1000),
        ):
            ((total,),) = ask(
                f"SELECT sum({column}) FROM {table} WHERE state_code = '{state}' AND year BETWEEN {first} AND {last}"
            )
            ((people,),) = ask(
                f"SELECT population FROM gld_us_counties__fct_state_year WHERE state_code = '{state}' AND year = {last}"
            )
            assert value(built, state, figure) == pytest.approx(times * total / people), figure


def test_a_rank_never_compares_two_years(built):
    rows = built.rows(
        f"SELECT figure, count(DISTINCT year), count(*), max(states) FROM {GOLD}.fct_state_figure GROUP BY 1"
    )
    assert len(rows) == len(FIGURES)
    assert all(years == 1 and n == states >= 45 for _, years, n, states in rows), rows


def test_ranks_say_what_a_state_is_first_in(built):
    first = dict(
        built.rows(
            f"SELECT figure, state FROM {GOLD}.fct_state_figure "
            "WHERE percentile = 100 AND split_part(standing, ' ', 1) IN ('best', 'worst', 'highest')"
        )
    )
    assert first["population"] == "California" and first["home_value_usd"] == "Hawaii"
    assert first["road_deaths_per_100k"] == "Mississippi" and first["no_health_insurance_pct"] == "Texas"
    ((least,),) = built.rows(
        f"SELECT state FROM {GOLD}.fct_state_figure WHERE figure = 'population' AND percentile = 0"
    )
    assert least == "Wyoming"
    ((then,),) = ask("SELECT population FROM gld_us_counties__fct_state_year WHERE state_code = 'TX' AND year = 2020")
    assert built.rows(
        f"SELECT value_5y_before FROM {GOLD}.fct_state_figure WHERE state_code = 'TX' AND figure = 'population'"
    ) == [(then,)]


def test_the_best_rank_is_that_of_the_better_end(built):
    texas = {
        r[0]: r[1:]
        for r in built.rows(
            f"SELECT figure, best_rank, worst_rank, standing, states FROM {GOLD}.fct_state_figure WHERE state = 'Texas'"
        )
    }
    best, worst, place, states = texas["no_health_insurance_pct"]  # the most uninsured people is the worst
    assert worst == 1 and best == states and place == f"worst of {states}"
    assert texas["population"][:3] == (None, None, "number 2 from the highest of 51")
    ((ends,),) = built.rows(f"SELECT count(DISTINCT figure) FROM {GOLD}.fct_state_figure WHERE best_rank = 1")
    assert ends == sum(bool(f.better) for f in FIGURES)
    first = dict(built.rows(f"SELECT figure, state FROM {GOLD}.fct_state_figure WHERE best_rank = 1"))
    high = dict(built.rows(f"SELECT figure, state FROM {GOLD}.fct_state_figure WHERE percentile = 100"))
    assert first["income_per_person_usd"] == high["income_per_person_usd"]


def test_similar_states_are_what_people_would_expect(built):
    first = dict(built.rows(f"SELECT state, similar_name FROM {GOLD}.fct_similar_state WHERE place_in_list = 1"))
    assert first["Alabama"] == "Kentucky" and first["North Dakota"] == "Nebraska" and first["California"] == "New York"
    ((n, most),) = built.rows(f"SELECT count(*), max(place_in_list) FROM {GOLD}.fct_similar_state")
    assert n == 51 * mod.NEIGHBOURS and most == mod.NEIGHBOURS


def test_every_table_joins_the_states_and_figures(built):
    for j in mod.pipeline.joins:
        if j.to.startswith("gld_state_profiles."):
            on = f"f.{j.column} = d.{j.to_column or j.column}"
            query = f"SELECT count(*) FROM lakehouse.{j.table} f ANTI JOIN lakehouse.{j.to} d ON {on}"
            assert built.rows(query) == [(0,)]


def test_a_domain_that_has_not_run_is_named_and_left_out(tmp_path):
    ctx = _build(tmp_path, "gld_roads.fct_state_year", "gld_hazards.fct_storm_month")
    assert ctx.out.message.endswith("without hazards_medallion, roads_medallion")
    assert value(ctx, "TX", "road_deaths_per_100k") is None and value(ctx, "TX", "population") > 30_000_000
    assert "gld_roads.fct_state_year" not in ctx.read
    assert len(ctx.rows(f"SELECT * FROM {GOLD}.dim_figure")) == len(FIGURES) - 2


def test_without_people_it_says_what_to_run(tmp_path):
    with pytest.raises(ValueError, match="us_counties_medallion first"):
        _build(tmp_path, NEEDED)


def test_each_figure_names_a_pipeline_that_makes_its_table():
    from openlakehouse.pipelines.execution import discover_pipelines

    made = {t: name for name, p in discover_pipelines().items() for s in p.steps for t in s.outputs}
    assert {f.figure: f.pipeline for f in FIGURES} == {f.figure: made[TABLES[f.tables[0]]] for f in FIGURES}
