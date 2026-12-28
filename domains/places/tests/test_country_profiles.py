"""Country profiles on real rows: the Gold tables of the other domains for every country, as they were on 2026-12-27."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import duckdb
import pyarrow.parquet as pq
import pytest
from openlakehouse_places import countries as mod
from openlakehouse_places.country_figures import FIGURES, NEEDED, OLDEST, TABLES
from pyiceberg.catalog.sql import SqlCatalog
from test_places_profiles import Ctx

with zipfile.ZipFile(Path(__file__).with_name("countries_gold.zip")) as z:
    ROWS = {name.removesuffix(".parquet"): pq.read_table(io.BytesIO(z.read(name))) for name in z.namelist()}
GOLD = "lakehouse.gld_country_profiles"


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
    return _build(tmp_path_factory.mktemp("countries"))


def ask(query: str) -> list[tuple]:
    """The tables of the other domains, without the code of this one."""
    con = duckdb.connect()
    for name, rows in ROWS.items():
        con.register(name.replace(".", "__"), rows)
    return con.sql(query).fetchall()


def value(ctx: Ctx, country: str, figure: str) -> float | None:
    ((v,),) = ctx.rows(f"SELECT {figure} FROM {GOLD}.fct_country_profile WHERE country_code = '{country}'")
    return v


def test_a_profile_has_the_newest_figures_of_the_other_domains(built):
    assert built.out.message == f"217 countries with {len(FIGURES)} figures"
    world = "FROM gld_countries__fct_country_year WHERE country_code = 'SWE'"
    for figure, query in {
        "population": f"SELECT arg_max(population, year) {world}",
        "clean_pct": "SELECT arg_max(clean_pct, year) FROM gld_electricity__fct_country_year "
        "WHERE country_code = 'SWE'",
        "policy_rate_pct": "SELECT arg_max(policy_rate_pct, month) FROM gld_central_banks__fct_country_month "
        "WHERE country_code = 'SWE'",
        "household_debt_pct": "SELECT arg_max(households_pct_gdp, quarter_end) FROM gld_credit__fct_country_quarter "
        "WHERE country_code = 'SWE'",
        "co2_per_person_tonnes": "SELECT arg_max(co2_per_person_tonnes, year) FROM gld_emissions__fct_area_year "
        "JOIN gld_emissions__dim_area USING (area_code) WHERE country_code = 'SWE'",
        "us_treasuries_usd": "SELECT arg_max(treasuries_usd, month_end) FROM gld_foreign_holdings__fct_country_month "
        "WHERE country_code = 'SWE'",
        "ai_models_3y": "SELECT sum(models) FROM gld_ai__fct_country_year "
        "WHERE country_code = 'SWE' AND year BETWEEN 2023 AND 2025",
        "gdp_growth_5y_pct": f"SELECT avg(gdp_growth_pct) {world} AND year BETWEEN 2021 AND 2025",
    }.items():
        assert value(built, "SWE", figure) == pytest.approx(ask(query)[0][0]), figure


def test_a_country_without_a_known_event_has_no_deaths(built):
    ((year,),) = ask("SELECT max(year) FROM gld_conflicts__fct_country_year WHERE NOT is_preliminary")
    ((killed,),) = ask(
        "SELECT 100000 * (SELECT sum(deaths) FROM gld_conflicts__fct_country_year "
        f"WHERE country_code = 'UKR' AND year = {year}) / population "
        f"FROM gld_countries__fct_country_year WHERE country_code = 'UKR' AND year = {year}"
    )
    assert killed > 100 and value(built, "UKR", "violence_deaths_per_100k") == pytest.approx(killed)
    assert value(built, "ISL", "violence_deaths_per_100k") == 0
    assert built.rows(
        f"SELECT DISTINCT year FROM {GOLD}.fct_country_figure WHERE figure = 'violence_deaths_per_100k'"
    ) == [(year,)]


def test_refugees_are_those_of_the_last_whole_year(built):
    ((year,),) = ask("SELECT max(year) FROM gld_refugees__fct_country_year WHERE is_complete")
    ((newest,),) = ask("SELECT max(year) FROM gld_refugees__fct_country_year")
    ((fled, hosted),) = ask(
        "SELECT 1000 * fled_from / population, 1000 * hosted / population FROM gld_refugees__fct_country_year "
        f"JOIN gld_countries__fct_country_year USING (country_code, year) WHERE country_code = 'UKR' AND year = {year}"
    )
    assert year == newest - 1 and fled > 100 > hosted
    assert value(built, "UKR", "fled_from_per_1000") == pytest.approx(fled)
    assert value(built, "UKR", "hosted_per_1000") == pytest.approx(hosted)


def test_ages_are_those_of_this_year_and_moves_are_no_forecast(built):
    area = "FROM gld_population__fct_area_year WHERE country_code = 'JPN'"
    ((now, change),) = ask(
        "SELECT year_now, change_to_2050_pct FROM gld_population__fct_area WHERE country_code = 'JPN'"
    )
    ((age, before),) = ask(
        f"SELECT max(median_age) FILTER (year = {now}), max(median_age) FILTER (year = {now} - 5) {area}"
    )
    ((year, moved),) = ask(
        f"SELECT max(year), arg_max(1000 * net_migration / population, year) {area} AND NOT is_forecast"
    )
    told = {
        f: (y, v, b)
        for f, y, v, b in built.rows(
            f"SELECT figure, year, value, value_5y_before FROM {GOLD}.fct_country_figure WHERE country_code = 'JPN'"
        )
    }
    assert told["median_age_years"] == (now, pytest.approx(age), pytest.approx(before)) and age > before > 45
    assert told["population_change_to_2050_pct"] == (now, pytest.approx(change), None) and change < -10
    assert year < now and told["net_migration_per_1000"][:2] == (year, pytest.approx(moved))


def test_a_country_that_the_catalogue_of_space_does_not_name_has_no_satellite(built):
    ((active, last, this_year),) = ask(
        "SELECT active_satellites, launches_last_year, this_year FROM gld_space__fct_country WHERE country_code = 'USA'"
    )
    assert value(built, "USA", "active_satellites") == active > 10_000
    assert value(built, "USA", "rocket_launches") == last > 100
    assert ask("SELECT count(*) FROM gld_space__fct_country WHERE country_code = 'ALB'") == [(0,)]
    assert value(built, "ALB", "active_satellites") == 0 == value(built, "ALB", "rocket_launches")
    ((year, standing),) = built.rows(
        f"SELECT year, standing FROM {GOLD}.fct_country_figure "
        "WHERE country_code = 'ALB' AND figure = 'rocket_launches'"
    )
    ((none,),) = built.rows(f"SELECT count(*) FROM {GOLD}.fct_country_profile WHERE rocket_launches = 0")
    # Shared with most countries, which is nothing special about one of them.
    assert year == this_year - 1 and standing == f"lowest of 217, with {none - 1} equal"


def test_the_strongest_of_several_teams_counts(built):
    ((best,),) = ask("SELECT max(rating) FROM gld_football__dim_team WHERE country_code = 'GBR'")
    assert value(built, "GBR", "football_rating") == best > 2000


def test_a_survey_that_is_too_old_is_left_out_and_its_year_is_told(built):
    newest = dict(
        ask("SELECT country_code, max(year) FROM gld_countries__fct_country_year WHERE gini IS NOT NULL GROUP BY 1")
    )
    last = max(newest.values())
    told = dict(built.rows(f"SELECT country_code, year FROM {GOLD}.fct_country_figure WHERE figure = 'gini'"))
    countries = {c for (c,) in ask("SELECT country_code FROM gld_countries__dim_country WHERE NOT is_group")}
    assert told == {c: y for c, y in newest.items() if y >= last - OLDEST and c in countries}
    assert len(set(told.values())) > 1 and len(told) < len(countries & set(newest))


def test_groups_of_countries_are_no_countries(built):
    groups = {c for (c,) in ask("SELECT country_code FROM gld_countries__dim_country WHERE is_group")}
    for table, column in (("fct_country_profile", "country_code"), ("fct_similar_country", "similar_country")):
        assert not groups & {c for (c,) in built.rows(f"SELECT DISTINCT {column} FROM {GOLD}.{table}")}


def test_ranks_and_percentiles(built):
    rows = built.rows(
        f"SELECT country_name, rank_in_world, percentile, countries FROM {GOLD}.fct_country_figure "
        "WHERE figure = 'population' ORDER BY value DESC"
    )
    assert [r[0] for r in rows[:2]] == ["India", "China"]
    assert rows[0][1:3] == (1, 100.0) and rows[-1][2] == 0 and len(rows) == rows[0][3] == 217
    ((then,),) = ask(
        "SELECT population FROM gld_countries__fct_country_year WHERE country_code = 'IND' AND year = 2020"
    )
    assert built.rows(
        f"SELECT value_5y_before FROM {GOLD}.fct_country_figure WHERE country_code = 'IND' AND figure = 'population'"
    ) == [(then,)]


def test_similar_countries_are_what_people_would_expect(built):
    first = dict(
        built.rows(f"SELECT country_name, similar_name FROM {GOLD}.fct_similar_country WHERE place_in_list = 1")
    )
    assert first["Sweden"] == "Denmark" and first["United States"] == "Australia"
    ((least, most),) = built.rows(f"SELECT min(figures), max(place_in_list) FROM {GOLD}.fct_similar_country")
    assert least >= mod.IN_COMMON and most == mod.NEIGHBOURS


def test_every_table_joins_the_countries_and_figures(built):
    for j in mod.pipeline.joins:
        on = f"f.{j.column} = d.{j.to_column or j.column}"
        assert built.rows(f"SELECT count(*) FROM lakehouse.{j.table} f ANTI JOIN lakehouse.{j.to} d ON {on}") == [(0,)]


def test_a_domain_that_has_not_run_is_named_and_left_out(tmp_path):
    ctx = _build(tmp_path, "gld_credit.fct_country_quarter", "gld_emissions.dim_area")
    assert ctx.out.message.endswith("without credit_medallion, emissions_medallion")
    assert value(ctx, "SWE", "household_debt_pct") is None and value(ctx, "SWE", "population") > 10_000_000
    assert "gld_credit.fct_country_quarter" not in ctx.read
    assert len(ctx.rows(f"SELECT * FROM {GOLD}.dim_figure")) == len(FIGURES) - 4


def test_without_countries_it_says_what_to_run(tmp_path):
    with pytest.raises(ValueError, match="countries_medallion first"):
        _build(tmp_path, NEEDED)


def test_each_figure_names_a_pipeline_that_makes_its_table():
    from openlakehouse.pipelines.execution import discover_pipelines

    made = {t: name for name, p in discover_pipelines().items() for s in p.steps for t in s.outputs}
    assert {f.figure: f.pipeline for f in FIGURES} == {f.figure: made[TABLES[f.tables[0]]] for f in FIGURES}
