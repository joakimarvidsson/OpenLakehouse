"""How tables fit together (ADR-0134). ``tests/e2e/test_42_joins.py`` checks the joins of the sources on real rows."""

from __future__ import annotations

import pytest
from openlakehouse import assistant, joins
from openlakehouse.db import MetricDef, session_scope
from openlakehouse.pipelines.base import Join
from openlakehouse.pipelines.execution import discover_pipelines


@pytest.fixture
def installed(monkeypatch):
    found = discover_pipelines()
    monkeypatch.setattr(joins, "runner", lambda: type("R", (), {"pipelines": found}))
    return found


def test_every_pipeline_with_a_dimension_says_how_to_join_it(installed):
    built = {t for p in installed.values() for s in p.steps for t in s.outputs}
    for p in installed.values():
        own = {t for s in p.steps for t in s.outputs if t.startswith("gld_")}
        assert {j.table for j in p.joins} <= own, p.name
        assert {j.to for j in p.joins} <= built, p.name
        dims = {t for t in own if ".dim_" in t}
        assert dims <= {j.to for j in p.joins}, p.name


def test_farm_goods_name_prices_that_exist():
    from openlakehouse_agriculture.products import PRICES
    from openlakehouse_commodities.series import SERIES

    assert set(PRICES.values()) <= {s[0] for s in SERIES.values()}


def test_a_table_is_seen_from_both_sides(installed):
    world = {"column": "country_code", "table": "gld_countries.dim_country", "table_column": "country_code"}
    assert joins.of("gld_europe.dim_country") == [
        world | {"matches": "one"},  # what it leads to comes first
        {"column": "country_code", "table": "gld_europe.fct_country_month", "table_column": "country_code"}
        | {"matches": "many"},
        {"column": "country_code", "table": "gld_europe.fct_indicator_month", "table_column": "country_code"}
        | {"matches": "many"},
    ]
    farm = [j for j in joins.of("gld_countries.dim_country") if j["table"] == "gld_agriculture.dim_country"]
    assert farm == [
        {"column": "country_code", "table": "gld_agriculture.dim_country", "table_column": "iso3", "matches": "many"}
    ]
    assert joins.of("gld_sales.orders") == []


def test_a_metric_with_a_lookup_is_a_join_too(installed, control_db):
    with session_scope() as db:
        lookups = [{"table": "gld_shop.dim_customers", "on": "customer", "key": "id", "columns": ["country"]}]
        for name in ("revenue", "orders"):  # the same join twice
            row = MetricDef(name=name, table_name="gld_shop.orders", expression="count(*)", created_by="u")
            row.lookups = lookups
            db.add(row)
        db.commit()
    assert joins.of("gld_shop.orders") == [
        {"column": "customer", "table": "gld_shop.dim_customers", "table_column": "id", "matches": "one"}
    ]


def test_the_sql_assistant_gets_the_dimensions_and_the_joins(monkeypatch):
    fact, dim, far = ("gld_farm", "harvests"), ("gld_farm", "places"), ("gld_world", "countries")
    monkeypatch.setattr(
        joins,
        "known",
        lambda: [
            Join("gld_farm.harvests", "gld_farm.places", "place"),
            Join("gld_farm.places", "gld_world.countries", "iso3", "code"),
            Join("gld_farm.harvests", "gld_gone.table", "x"),
        ],
    )
    tables = [fact, dim, far, *(("gld_x", f"harvests_{i}") for i in range(5))]
    monkeypatch.setattr(assistant, "list_all_tables", lambda: tables)
    monkeypatch.setattr(assistant, "load_columns", lambda ns, t: [("place", "string")])
    got = assistant.gather_context("harvests of a farm", [], 1)
    assert [(t.namespace, t.name) for t in got] == [fact, dim]  # not what the dimension leads to, nor what is not there
    text = assistant.sql_messages("harvests of a farm", got, "duckdb")[0]["content"]
    assert "How they join:\n- lakehouse.gld_farm.harvests.place = lakehouse.gld_farm.places.place" in text
    assert "gld_world" not in text and "gld_gone" not in text


FARM = "lakehouse.gld_agriculture.fct_product_country_year"
FARM_COUNTRY = "lakehouse.gld_agriculture.dim_country"
WORLD = "lakehouse.gld_countries.dim_country"
PEOPLE = "lakehouse.gld_countries.fct_country_year"


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT 1 FROM {FARM} f JOIN {FARM_COUNTRY} a USING (country_code) JOIN {WORLD} w ON w.country_code = a.iso3",
        f"SELECT 1 FROM {FARM} f JOIN {FARM_COUNTRY} a ON a.country_code = f.country_code "
        f"JOIN {PEOPLE} y ON y.country_code = a.iso3 AND y.year = f.market_year",  # without the dimension in between
        f"SELECT 1 FROM {FARM} f, {PEOPLE} y WHERE y.year = f.market_year",  # no join names a year
        f"SELECT 1 FROM {FARM} a JOIN {FARM} b ON a.country_code = b.product_code",  # of one table, nothing is known
        f"SELECT 1 FROM {FARM} f JOIN gld_shop.orders o ON o.country = f.country_code",  # nor of tables of others
        f"SELECT 1 FROM (SELECT * FROM {FARM}) f JOIN {WORLD} w ON w.country_code = f.country_code",  # not looked into
        "SELECT 1",
        "SELEC nonsense FROM",
    ],
)
def test_joins_that_fit_or_that_nothing_is_known_of_are_left_alone(installed, control_db, sql):
    assert joins.doubtful(sql) is None


@pytest.mark.parametrize(
    "sql, left, right",
    [
        (f"SELECT 1 FROM {FARM} f JOIN {WORLD} w ON f.country_code = w.country_code", "country_code", "country_code"),
        (f"SELECT 1 FROM {FARM} f JOIN {WORLD} w USING (country_code)", "country_code", "country_code"),
        (f"SELECT 1 FROM {FARM} f JOIN {WORLD} w ON w.iso2 = f.country_code", "iso2", "country_code"),
        (f"WITH x AS (SELECT 1 FROM {FARM} f, {WORLD} w WHERE f.country_code = w.iso2) FROM x", "country_code", "iso2"),
    ],
)
def test_a_join_over_different_codes_is_told_the_right_way(installed, control_db, sql, left, right):
    found = joins.doubtful(sql)
    assert (found.left.split(".")[-1], found.right.split(".")[-1]) == (left, right)
    assert found.tables == {t.removeprefix("lakehouse.") for t in (FARM, FARM_COUNTRY, WORLD)}
    said = joins.note(found)
    assert "gld_agriculture.dim_country.iso3 = gld_countries.dim_country.country_code" in said
    assert "gld_agriculture.fct_product_country_year.country_code = gld_agriculture.dim_country.country_code" in said


def test_two_tables_with_the_same_codes_need_none_in_between(installed, control_db):
    """Both dimensions join the countries. A small model that was sent over them wrote the same wrong query again."""
    banks, economies = "lakehouse.gld_central_banks.dim_country", "lakehouse.gld_economies.dim_economy"
    wrong = f"SELECT 1 FROM {banks} b JOIN {economies} e ON b.country_code = e.country_code"
    found = joins.doubtful(wrong)
    assert found.instead == "gld_central_banks.dim_country.country_code = gld_economies.dim_economy.economy_code"
    assert found.tables == {"gld_central_banks.dim_country", "gld_economies.dim_economy"}
    assert f"The right join is: {found.instead}. Correct the query" in joins.note(found)
    assert joins.doubtful(wrong.replace("e.country_code", "e.economy_code")) is None
    found = joins.doubtful(f"SELECT 1 FROM {FARM_COUNTRY} a JOIN {PEOPLE} y ON a.country_code = y.country_code")
    assert found.instead == "gld_agriculture.dim_country.iso3 = gld_countries.fct_country_year.country_code"


def test_no_table_is_named_that_the_caller_cannot_see(installed, control_db, monkeypatch):
    from openlakehouse.routers import mcp
    from openlakehouse.security import Principal

    p = Principal(id="u", username="u", role="analyst")
    monkeypatch.setattr(mcp, "reader", lambda p: p)
    sql = f"SELECT 1 FROM {FARM} f JOIN {WORLD} w ON w.iso2 = f.country_code"
    monkeypatch.setattr(mcp.catalog_routes, "seen_by", lambda p, env, idents: idents)
    assert "different codes" in mcp.join_note(p, sql)
    monkeypatch.setattr(mcp.catalog_routes, "seen_by", lambda p, env, idents: set(sorted(idents)[1:]))
    assert mcp.join_note(p, sql) == ""


def test_metrics_and_dashboards_of_the_platform_join_the_right_way(installed, control_db):
    from openlakehouse import dashboards

    checked = 0
    for t in dashboards.TEMPLATES.values():
        for w in t["widgets"]:
            if w.get("sql"):
                checked += " join " in w["sql"].lower()
                assert joins.doubtful(w["sql"].replace("$", "")) is None, w["title"]
    assert checked > 20


COLUMNS = {
    "gld_agriculture.fct_product_country_year": ["country_code", "market_year", "production_t"],
    "gld_countries.fct_country_year": ["country_code", "year", "population"],
    "gld_agriculture.dim_country": ["country_code", "iso3", "newest_year"],
}


@pytest.mark.parametrize(
    "sql",
    [
        f"SELECT 1 FROM {FARM} f JOIN {PEOPLE} y ON y.year = f.market_year",
        f"SELECT 1 FROM {FARM} f JOIN {PEOPLE} y ON true WHERE year = 2024 AND market_year = 2024",  # without an alias
        f"SELECT f.market_year, y.year FROM {FARM} f, {PEOPLE} y",  # shown, so nobody takes one for another
        f"SELECT 1 FROM {PEOPLE} a JOIN {PEOPLE} b USING (country_code, year)",
        f"SELECT 1 FROM {PEOPLE} a NATURAL JOIN {PEOPLE} b",
        f"SELECT 1 FROM {FARM} f JOIN {FARM_COUNTRY} c USING (country_code)",  # one table with periods
        f"SELECT 1 FROM {FARM} f JOIN gld_shop.orders o ON o.country = f.country_code",  # nothing known of the other
        f"SELECT (SELECT max(population) FROM {PEOPLE}) FROM {FARM} f",  # one number, not a join
        f"SELECT 1 FROM {FARM} f WHERE market_year = 2024 AND EXISTS (SELECT 1 FROM {PEOPLE} y WHERE y.year = 2024)",
        "SELECT 1",
        "SELEC nonsense FROM",
    ],
)
def test_queries_that_say_which_period_they_want_are_left_alone(sql):
    assert joins.mixed_periods(sql, lambda t: COLUMNS.get(t, [])) is None


@pytest.mark.parametrize(
    "sql",
    [
        # What a small model wrote for "wheat per inhabitant in 2024": it took the population of 1960.
        f"SELECT f.production_t, y.population FROM {FARM} f JOIN {FARM_COUNTRY} d ON f.country_code = d.country_code "
        f"JOIN {PEOPLE} y ON d.iso3 = y.country_code WHERE f.market_year = 2024 LIMIT 1",
        f"WITH x AS (SELECT 1 FROM {FARM} f, {PEOPLE} y WHERE market_year = 2024) SELECT * FROM x",
    ],
)
def test_a_join_of_every_year_is_noticed(sql):
    found = joins.mixed_periods(sql, lambda t: COLUMNS.get(t, []))
    assert (found.table, found.column) == ("gld_countries.fct_country_year", "year")
    want = "gld_countries.fct_country_year.year = gld_agriculture.fct_product_country_year.market_year"
    assert want in joins.mixed_note(found)


def test_periods_are_checked_as_the_user(installed, control_db, monkeypatch):
    from openlakehouse.routers import mcp
    from openlakehouse.security import Principal

    p = Principal(id="u", username="u", role="analyst")
    monkeypatch.setattr(mcp, "reader", lambda p: p)
    sql = f"SELECT 1 FROM {FARM} f JOIN {FARM_COUNTRY} d USING (country_code) JOIN {PEOPLE} y "
    sql += "ON d.iso3 = y.country_code WHERE f.market_year = 2024"
    monkeypatch.setattr(mcp.catalog_routes, "column_names", lambda p, env, t: COLUMNS[t])
    assert "mixes periods" in mcp.join_note(p, sql)
    monkeypatch.undo()
    monkeypatch.setattr(mcp.catalog_routes, "seen_by", lambda p, env, idents: set())
    assert mcp.catalog_routes.column_names(p, "prod", "gld_countries.fct_country_year") == []
