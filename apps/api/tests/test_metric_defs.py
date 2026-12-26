"""Metrics that are defined once and asked for by name (ADR-0096)."""

from __future__ import annotations

import duckdb
import pyarrow as pa
import pytest
from openlakehouse import metric_defs as md
from openlakehouse.lakehouse.query import QueryService
from test_agent import call as says
from test_agent import env as agent  # noqa: F401 - the assistant with a scripted model

ORDERS = pa.table(
    {
        "country": ["SE", "SE", "NO", "NO"],
        "status": ["paid", "paid", "paid", "void"],
        "day": pa.array(["2026-01-05", "2026-02-03", "2026-02-10", "2026-02-11"]).cast(pa.date32()),
        "amount": [10.0, 20.0, 5.0, 99.0],
    }
)
REVENUE = {
    "name": "revenue",
    "description": "Paid orders, also called sales.",
    "table": "gld_sales.orders",
    "expression": "sum(amount)",
    "filter": "status = 'paid'",
    "time_column": "day",
    "dimensions": ["country"],
    "unit": "EUR",
}
COLUMNS = md.Columns({n: (n, t) for n, t in (("amount", "double"), ("country", "string"), ("day", "date"))})


class _Engine:
    def __init__(self, con):
        self.con = con

    def cursor(self):
        return self.con.cursor()


@pytest.fixture
def lake(agent, monkeypatch, tmp_path):  # noqa: F811
    """The same rows in a catalog, for the definition, and in DuckDB, for the queries."""
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.routers import mcp
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("gld_sales")
    cat.create_table("gld_sales.orders", schema=ORDERS.schema)
    monkeypatch.setattr(catalog_routes, "principal_catalog", lambda p, env="prod", access=None: cat)
    con = duckdb.connect(":memory:")
    con.register("o", ORDERS)
    con.execute("ATTACH ':memory:' AS lakehouse; CREATE SCHEMA lakehouse.gld_sales")
    con.execute("CREATE TABLE lakehouse.gld_sales.orders AS SELECT * FROM o")
    svc = QueryService()
    monkeypatch.setattr(svc, "_engine", lambda access, environment="prod": _Engine(con))
    monkeypatch.setattr(mcp, "query_service", lambda: svc)
    yield agent
    con.close()


def _post(lake, path="", role="engineer", **body):
    return lake["req"]("POST", f"/metric-definitions{path}", role, json=body)


def test_one_definition_answers_by_time_and_dimension(lake):
    made = _post(lake, **REVENUE)
    assert made.status_code == 201, made.text
    assert made.json()["filter"] == "\"status\" = 'paid'"
    assert [m["name"] for m in lake["req"]("GET", "/metric-definitions", "viewer").json()] == ["revenue"]

    def ask(**q):
        r = _post(lake, "/revenue/query", "analyst", **q)
        assert r.status_code == 200, r.text
        return r.json()["rows"]

    assert ask() == [[35.0]]  # the void order does not count
    assert ask(by=["COUNTRY"]) == [["SE", 30.0], ["NO", 5.0]]
    assert [r[1] for r in ask(grain="month")] == [10.0, 25.0]
    assert ask(since="2026-02-01", until="2026-02-10") == [[20.0]]
    assert ask(filters=[{"column": "country", "op": "in", "value": ["NO", "x' OR 1=1 --"]}]) == [[5.0]]
    out = _post(lake, "/revenue/query", "analyst", by=["country"]).json()
    assert out["unit"] == "EUR" and "GROUP BY" in out["sql"]
    assert _post(lake, "/revenue/query", "viewer").status_code == 403


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"expression": "amount"}, "inside an aggregate"),
        ({"expression": "1"}, "must aggregate a column"),
        ({"expression": "sum(nope)"}, "not a column"),
        ({"expression": "sum(amount)) FROM x --"}, "not valid SQL"),
        ({"expression": "sum(amount), 1"}, "one SQL expression"),
        ({"expression": "(SELECT max(amount) FROM lakehouse.gld_sales.orders)"}, "subquery"),
        ({"expression": "sum(amount) OVER ()"}, "window"),
        ({"filter": "status = 'paid' GROUP BY 1"}, "not valid SQL"),
        ({"filter": "country IN (SELECT 'SE')"}, "subquery"),
        ({"time_column": "country"}, "not a date"),
        ({"dimensions": ["nope"]}, "not a column"),
        ({"name": "country"}, "name of the metric"),
        ({"name": "Net Revenue"}, "starts with a letter"),
        ({"table": "gld_sales.nope"}, "not found"),
    ],
)
def test_definitions_that_cannot_work_are_refused(lake, change, why):
    r = _post(lake, **{**REVENUE, **change})
    assert r.status_code == 422 and why in r.json()["detail"], r.text


@pytest.mark.parametrize(
    ("q", "why"),
    [
        ({"by": ["status"]}, "Its dimensions: country"),
        ({"filters": [{"column": "amount", "value": 1}]}, "cannot be split or filtered"),
        ({"filters": [{"column": "country", "value": ["SE"]}]}, "one value with the others"),
        ({"filters": [{"column": "country", "op": "in", "value": []}]}, "at least one value"),
        ({"since": "yesterday"}, "must be a date"),
    ],
)
def test_questions_outside_the_definition_are_refused(q, why):
    with pytest.raises(md.MetricError, match=why):
        md.compile_query(md.MetricIn(**REVENUE), md.MetricQuery(**q))
    timeless = md.MetricIn(**{**REVENUE, "time_column": None})
    with pytest.raises(md.MetricError, match="no time column"):
        md.compile_query(timeless, md.MetricQuery(grain="day"))


def test_column_names_that_need_quotes():
    odd = md.Columns({"order id": ("Order ID", "long"), "group": ("group", "string")})
    m = md.MetricIn(name="orders", table="gld_sales.t", expression='count(DISTINCT "order id")', dimensions=["GROUP"])
    out, probe = md.check(m, odd)
    con = duckdb.connect(":memory:")
    con.execute("ATTACH ':memory:' AS lakehouse; CREATE SCHEMA lakehouse.gld_sales")
    con.execute('CREATE TABLE lakehouse.gld_sales.t AS SELECT 1 AS "Order ID", \'a\' AS "group"')
    con.execute(probe)
    assert con.execute(md.compile_query(out, md.MetricQuery(by=["group"]))).fetchall() == [("a", 1)]


def test_roles_history_and_restore(lake):
    assert _post(lake, role="analyst", **REVENUE).status_code == 403
    assert _post(lake, **REVENUE).status_code == 201
    assert _post(lake, **REVENUE).status_code == 409

    def go(method, path, role="engineer", **kw):
        return lake["req"](method, f"/metric-definitions{path}", role, **kw)

    changed = {**REVENUE, "filter": ""}
    assert go("PUT", "/revenue", "analyst", json=changed).status_code == 403
    assert go("PUT", "/revenue", json={**changed, "name": "sales"}).status_code == 422
    assert go("PUT", "/revenue", json=changed).json()["filter"] == ""
    (v,) = go("GET", "/revenue/versions").json()
    assert v["changes"] == ["filter"]
    assert go("POST", f"/revenue/versions/{v['id']}/restore").json()["filter"] == "\"status\" = 'paid'"
    assert go("POST", f"/revenue/versions/{v['id']}/restore").status_code == 409
    assert go("DELETE", "/revenue").status_code == 204
    assert _post(lake, "/revenue/query", "analyst").status_code == 404
    (gone,) = go("GET", "/deleted").json()
    assert go("POST", f"/revenue/versions/{gone['version_id']}/restore").status_code == 200
    assert go("GET", "/deleted").json() == []


def test_the_assistant_uses_a_metric_once_there_is_one(lake):
    def offered():
        lake["turn"]("analyst", "What were our sales per country?")
        first = lake["local"].requests[-1]
        return {t["function"]["name"] for t in first["tools"]}, first["messages"][0]["content"]

    names, system = offered()
    assert not {"list_metrics", "query_metric"} & names and "metric" not in system.lower().replace("metrics:", "")
    _post(lake, **REVENUE)
    names, system = offered()
    assert {"list_metrics", "query_metric"} <= names and "- revenue: Paid orders, also called sales." in system

    lake["local"].script = [
        says("query_metric", {"metric": "revenue", "by": ["status"]}),
        says("query_metric", {"metric": "revenue", "by": ["country"]}, "c2"),
        {"content": "Revenue was 30 EUR in SE and 5 EUR in NO."},
    ]
    out = lake["turn"]("analyst", "What were our sales per country?").json()
    assert [s["ok"] for s in out["steps"]] == [False, True] and "30 EUR" in out["answer"]
    results = [m["content"] for m in lake["local"].requests[-1]["messages"] if m["role"] == "tool"]
    assert "Its dimensions: country" in results[0] and '"SE"' in results[1]


def test_a_metric_shows_up_in_what_uses_a_column(lake):
    _post(lake, **REVENUE)
    url = "/catalog/tables/gld_sales/orders/usage"
    (use,) = lake["req"]("GET", url, "viewer").json()["used_by"]
    assert use == {"kind": "metric", "name": "revenue", "columns": ["country", "status", "day", "amount"]}
    assert len(lake["req"]("GET", f"{url}?column=amount", "viewer").json()["used_by"]) == 1
