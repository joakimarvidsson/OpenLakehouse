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
