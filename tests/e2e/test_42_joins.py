"""The joins that the pipelines name (ADR-0134), checked on the rows of the sources."""

from __future__ import annotations

import pytest

LOADED = {
    "commodities_medallion": "gld_commodities",
    "agriculture_medallion": "gld_agriculture",
    "countries_medallion": "gld_countries",
    "europe_medallion": "gld_europe",
    "electricity_medallion": "gld_electricity",
}


@pytest.fixture(scope="module")
def loaded(users) -> None:
    eng = users["engineer"]
    there = {n["name"] for n in eng.ok("GET", "/catalog/namespaces")}
    runs = [
        eng.ok("POST", f"/pipelines/{p}/runs", json={"params": {}})["id"] for p, ns in LOADED.items() if ns not in there
    ]
    for run in runs:
        eng.assert_succeeded(run)


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


def test_every_join_finds_its_rows(users, loaded):
    """Each key is there once in the dimension, and rows find it: all of them inside one source. Across two, some do:
    of prices, the recorded ones are only a few."""
    api = users["analyst"]
    checked = set()
    for ns in [n["name"] for n in api.ok("GET", "/catalog/namespaces") if n["name"].startswith("gld_")]:
        for t in api.ok("GET", f"/catalog/namespaces/{ns}/tables"):
            table = f"{ns}.{t['name']}"
            for j in api.ok("GET", f"/catalog/tables/{ns}/{t['name']}/joins"):
                if j["matches"] == "many":
                    continue
                other, key = f"lakehouse.{j['table']}", j["table_column"]
                assert sql(api, f"SELECT count(*) - count(DISTINCT {key}) FROM {other}") == [[0]], j
                ((given, found),) = sql(
                    api,
                    f"SELECT count(a.{j['column']}), count(b.{key}) "
                    f"FROM lakehouse.{table} a LEFT JOIN {other} b ON a.{j['column']} = b.{key}",
                )
                assert found and (found == given or not j["table"].startswith(f"{ns}.")), (
                    table,
                    j,
                    found,
                    given,
                )
                checked.add((table, j["table"]))
    assert {
        ("gld_agriculture.fct_product_country_year", "gld_agriculture.dim_country"),
        ("gld_agriculture.dim_country", "gld_countries.dim_country"),
        ("gld_agriculture.dim_product", "gld_commodities.dim_commodity"),
        ("gld_europe.dim_country", "gld_countries.dim_country"),
        ("gld_electricity.dim_country", "gld_countries.dim_country"),
    } <= checked


def test_an_assistant_is_told_with_the_columns(users, loaded):
    call = {"name": "describe_table", "arguments": {"namespace": "gld_agriculture", "table": "dim_country"}}
    r = users["viewer"].c.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": call},
        headers={"Accept": "application/json, text/event-stream"},
    )
    found = r.json()["result"]["structuredContent"]
    assert {
        "column": "iso3",
        "table": "gld_countries.dim_country",
        "table_column": "country_code",
        "matches": "one",
    } in found["joins"]


def test_both_tables_can_be_shown_at_once(users, loaded):
    """What **Query both** opens, although both tables have a column country_code."""
    out = users["analyst"].ok(
        "POST",
        "/sql/execute",
        json={
            "sql": "SELECT *\nFROM lakehouse.gld_agriculture.dim_country AS a\n"
            "JOIN lakehouse.gld_countries.dim_country AS b ON a.iso3 = b.country_code\nLIMIT 100",
            "engine": "duckdb",
        },
    )
    assert out["rows"] and len(out["columns"]) == len(out["rows"][0])


def test_a_dashboard_puts_three_sources_together(users, loaded, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/food-and-prices", json={"name": f"Harvests {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values()), results
    (kg,) = [w["id"] for w in board["widgets"] if w["chart"]["type"] == "map"]
    assert results[kg]["rows"][0][0] == "USA"
