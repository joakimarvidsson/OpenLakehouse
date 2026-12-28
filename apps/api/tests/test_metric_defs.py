"""Metrics that are defined once and asked for by name (ADR-0096)."""

from __future__ import annotations

import duckdb
import pyarrow as pa
import pytest
from openlakehouse import metric_defs as md
from openlakehouse.lakehouse.query import QueryService
from test_actions import connect, tool
from test_actions import env as apps  # noqa: F401 - a connected app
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


# ------------------------------------------------------------------ columns of other tables (ADR-0103)

COUNTRIES = {"table": "gld_sales.countries", "on": "country", "key": "code", "columns": ["Region", "currency"]}


@pytest.fixture
def countries(lake):
    """A table with one row per country. NO is not in it."""
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.routers import mcp

    names = [pa.field(n, pa.string()) for n in ("code", "Region", "currency", "status")]
    catalog_routes.principal_catalog(None).create_table("gld_sales.countries", schema=pa.schema(names))
    con = mcp.query_service()._engine("read").con
    con.execute("CREATE TABLE lakehouse.gld_sales.countries (code TEXT, Region TEXT, currency TEXT, status TEXT)")
    con.execute("INSERT INTO lakehouse.gld_sales.countries VALUES ('SE', 'North', 'SEK', 'x'), (NULL, 'a', 'b', 'c')")
    return con


def _values(lake, **question):
    r = _post(lake, "/revenue/query", "analyst", **question)
    assert r.status_code == 200, r.text
    return r.json()


def test_a_metric_splits_by_columns_of_another_table(lake, countries):
    made = _post(lake, **REVENUE, lookups=[COUNTRIES])
    assert made.status_code == 201, made.text
    assert made.json()["dimensions"] == ["country"] and made.json()["lookups"] == [COUNTRIES]
    out = _values(lake, by=["region"])  # orders without a match keep their value
    assert out["rows"] == [["North", 30.0], [None, 5.0]] and [c["name"] for c in out["columns"]] == [
        "Region",
        "revenue",
    ]
    # A column that both tables have, here status, is the one of the metric's table.
    out = _values(lake, grain="month", by=["currency"], filters=[{"column": "Region", "value": "North"}])
    assert [r[1:] for r in out["rows"]] == [["SEK", 10.0], ["SEK", 20.0]]
    assert "countries" not in _values(lake, by=["country"])["sql"]  # read only when it is needed
    assert _values(lake)["rows"] == [[35.0]]

    countries.execute("INSERT INTO lakehouse.gld_sales.countries VALUES ('SE', 'North', 'EUR', 'x')")
    assert _values(lake, by=["Region"])["rows"] == [["North", 30.0], [None, 5.0]]  # never counted twice
    again = _post(lake, **{**REVENUE, "name": "again"}, lookups=[COUNTRIES])
    assert again.status_code == 422 and "code is not unique in gld_sales.countries" in again.json()["detail"]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"table": "gld_sales.nope"}, "Table gld_sales.nope not found"),
        ({"on": "nope"}, "lookup column 'nope' is not a column of gld_sales.orders"),
        ({"key": ""}, "The key 'country' is not a column of gld_sales.countries"),
        ({"columns": ["nope"]}, "The dimension 'nope' is not a column of gld_sales.countries"),
        ({"columns": []}, "at least 1 item"),
    ],
)
def test_lookups_that_cannot_work_are_refused(lake, countries, change, message):
    r = _post(lake, **REVENUE, lookups=[COUNTRIES | change])
    assert r.status_code == 422 and message in r.text


def test_dimension_names_are_unique_and_a_missing_one_explains_lookups(lake, countries):
    r = _post(lake, **REVENUE, lookups=[COUNTRIES, COUNTRIES])
    assert r.status_code == 422 and "same name" in r.text
    r = _post(lake, **REVENUE | {"dimensions": ["region"]})
    assert r.status_code == 422 and "for a column of another table, use lookups" in r.text
    # Names of a lookup may come back as dimensions, as list_metrics shows them.
    r = _post(lake, **REVENUE | {"dimensions": ["country", "Region"]}, lookups=[COUNTRIES])
    assert r.status_code == 201 and r.json()["dimensions"] == ["country"]


def test_a_lookup_shows_up_in_what_uses_its_columns(lake, countries):
    _post(lake, **REVENUE, lookups=[COUNTRIES])
    use = lambda t, q="": lake["req"]("GET", f"/catalog/tables/gld_sales/{t}/usage{q}", "viewer").json()["used_by"]  # noqa: E731
    assert use("countries") == [{"kind": "metric", "name": "revenue", "columns": ["code", "Region", "currency"]}]
    assert use("countries", "?column=status") == [] and len(use("orders", "?column=status")) == 1


def test_a_model_sees_all_dimensions():
    m = md.MetricIn(**REVENUE, lookups=[COUNTRIES])
    assert md.for_model(m)["dimensions"] == ["country", "Region", "currency"]
    assert "lookups" in md.content(type("Row", (), {**m.model_dump(), "table_name": m.table}))


# ------------------------------------------------------------------ on dashboards


@pytest.fixture
def board(lake, monkeypatch):
    """A dashboard with the metric over time, from a day that its reader chooses."""
    from openlakehouse import dashboards as dash
    from openlakehouse.routers import mcp

    monkeypatch.setattr(dash, "query_service", mcp.query_service)
    assert _post(lake, **REVENUE).status_code == 201
    widget = {
        "title": "Revenue",
        "metric": {"name": "revenue", "grain": "month", "since": "$start"},
        "chart": {"type": "line", "x": "month", "y": ["revenue"]},
    }
    body = {
        "name": "Sales",
        "parameters": [{"name": "start", "type": "date", "default": "2026-02-01"}],
        "widgets": [widget],
    }
    r = lake["req"]("POST", "/dashboards", "analyst", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _refresh(lake, board, force=False, **params):
    body = {"force": force, "params": params}
    r = lake["req"]("POST", f"/dashboards/{board['id']}/refresh", "analyst", json=body)
    assert r.status_code == 200, r.text
    (out,) = r.json()["results"].values()
    return out


def test_a_dashboard_follows_the_definition(lake, board):
    assert [r[1] for r in _refresh(lake, board)["rows"]] == [25.0]
    assert [r[1] for r in _refresh(lake, board, start="2026-01-01")["rows"]] == [10.0, 25.0]
    (m,) = lake["req"]("GET", "/metric-definitions", "viewer").json()
    assert m["dashboards"] == [{"id": board["id"], "name": "Sales"}]
    uses = lake["req"]("GET", "/catalog/tables/gld_sales/orders/usage?column=status", "viewer").json()["used_by"]
    assert [(u["kind"], u["name"]) for u in uses] == [("dashboard", "Sales"), ("metric", "revenue")]

    assert _refresh(lake, board)["cached"]
    changed = {**REVENUE, "filter": ""}
    assert lake["req"]("PUT", "/metric-definitions/revenue", "engineer", json=changed).status_code == 200
    after = _refresh(lake, board)  # the cached values of the old definition are gone
    assert not after["cached"] and [r[1] for r in after["rows"]] == [124.0]

    assert lake["req"]("DELETE", "/metric-definitions/revenue", "engineer").status_code == 204
    gone = _refresh(lake, board)
    assert gone["status"] == "rejected" and "There is no metric 'revenue'" in gone["error"]


def test_what_a_widget_may_show_of_a_metric(lake, board):
    url = f"/dashboards/{board['id']}/widgets"

    def add(metric, **more):
        body = {"title": "w", "metric": metric, **more}
        return lake["req"]("POST", url, "analyst", json=body)

    for metric, more, why in (
        ({"name": "nope"}, {}, "There is no metric"),
        ({"name": "revenue", "by": ["status"]}, {}, "Its dimensions: country"),
        ({"name": "revenue", "since": "$nope"}, {}, "must be a date"),
        ({"name": "revenue"}, {"sql": "SELECT 1"}, "exactly one of"),
        ({"name": "revenue"}, {"engine": "trino"}, "DuckDB"),
    ):
        r = add(metric, **more)
        assert r.status_code == 422 and why in r.json()["detail"], r.text

    # The parameter is in use, and a widget can go from a metric to SQL and back.
    r = lake["req"]("PATCH", f"/dashboards/{board['id']}", "analyst", json={"parameters": []})
    assert r.status_code == 422
    (w,) = board["widgets"]
    for source, other in (({"sql": "SELECT 1 AS month, 2 AS revenue"}, "metric"), ({"metric": w["metric"]}, "sql")):
        r = lake["req"]("PATCH", f"{url}/{w['id']}", "analyst", json=source)
        assert r.status_code == 200, r.text
        assert r.json()["widgets"][0][other] is None
    versions = lake["req"]("GET", f"/dashboards/{board['id']}/versions", "analyst").json()
    r = lake["req"]("POST", f"/dashboards/{board['id']}/versions/{versions[0]['id']}/restore", "analyst")
    assert r.json()["widgets"][0]["sql"].startswith("SELECT 1") and r.json()["widgets"][0]["metric"] is None


def test_a_metric_widget_in_the_project_files(lake):
    import json

    assert _post(lake, **REVENUE).status_code == 201
    assert lake["req"]("POST", "/projects", "engineer", json={"name": "shop"}).status_code == 201
    widgets = [{"title": "Revenue", "metric": {"name": "revenue"}, "chart": {"type": "kpi", "y": ["revenue"]}}]
    body = {"name": "Sales", "project": "shop", "widgets": widgets}
    assert lake["req"]("POST", "/dashboards", "engineer", json=body).status_code == 201
    files = lake["req"]("GET", "/projects/shop/files", "engineer").json()["files"]
    (path,) = [f for f in files if f.startswith("dashboards/")]  # no .sql file
    assert json.loads(files[path])["widgets"][0]["metric"]["name"] == "revenue"

    def put(files):
        r = lake["req"]("POST", "/projects/shop/files", "engineer", json={"files": files, "dry_run": False})
        return r.status_code, r.json()

    assert put(files)[1]["applied"] is False  # nothing changed
    split = files[path].replace('"by": []', '"by": ["country"]')
    assert put({**files, path: split})[1]["changes"][0]["changes"] == ["widget 'Revenue' changed"]
    status, out = put({**files, path: split.replace('"name": "revenue"', '"name": "nope"')})
    assert status == 422 and "There is no metric" in out["detail"]


# ------------------------------------------------------------------ asked for by connected apps


def test_a_connected_app_asks_for_a_metric_and_then_for_a_change(apps, monkeypatch):  # noqa: F811
    from openlakehouse.routers import mcp

    con = duckdb.connect(":memory:")
    con.execute("ATTACH ':memory:' AS lakehouse; CREATE SCHEMA lakehouse.gld_markets")
    con.execute("CREATE TABLE lakehouse.gld_markets.daily_close AS SELECT 'AAA' AS symbol, 10.5 AS close_usd")
    svc = QueryService()
    monkeypatch.setattr(svc, "_engine", lambda access, environment="prod": _Engine(con))
    monkeypatch.setattr(mcp, "query_service", lambda: svc)
    client, auth = apps["client"], {"Authorization": f"Bearer {apps['sessions']['ana']}"}
    tok = connect(apps)

    def ask(**a):
        return tool(apps, tok, "request_metric", name="avg_close", reason="asked often", **a)["result"]

    def approve(out):
        return client.post(f"/api/actions/{out['structuredContent']['id']}/approve", headers=auth).json()

    where = {"table": "gld_markets.daily_close", "expression": "avg(close_usd)"}
    for bad, why in (({}, "table"), ({**where, "expression": "close_usd"}, "aggregate")):
        out = ask(**bad)
        assert out["isError"] and why in out["content"][0]["text"], out
    first, twin = ask(**where), ask(**where)
    assert client.get("/api/metric-definitions", headers=auth).json() == []  # nothing before the person approves
    assert approve(first)["result"] == {"metric": "avg_close"}
    assert "already a metric" in approve(twin)["result"]["error"]

    out = ask(**where)
    assert out["isError"] and "already is defined like this" in out["content"][0]["text"]
    change, late = ask(dimensions=["symbol"]), ask(unit="USD")
    listed = client.get("/api/actions?status=pending", headers=auth).json()
    payload = next(r["payload"] for r in listed if r["id"] == change["structuredContent"]["id"])
    assert payload["before"]["dimensions"] == [] and payload["metric"]["expression"] == payload["before"]["expression"]
    assert approve(change)["status"] == "approved"
    assert "was changed since the request" in approve(late)["result"]["error"]
    (m,) = client.get("/api/metric-definitions", headers=auth).json()
    assert m["dimensions"] == ["symbol"] and m["unit"] == ""


# ------------------------------------------------------------------ drafted by the model


def test_drafts_are_checked_and_made_from_metadata_only(lake):
    import json

    assert _post(lake, **REVENUE).status_code == 201
    drafts = [
        {"name": "orders", "expression": "count(*)", "time_column": "DAY", "dimensions": ["country", "nope"]},
        {"name": "average_order", "expression": "avg(amount)", "time_column": "country", "unit": "EUR"},
        {"name": "sales", "expression": "sum(amount)", "filter": "status = 'paid'"},  # revenue under another name
        {"name": "revenue", "expression": "max(amount)"},  # a name that is taken
        {"name": "broken", "expression": "amount"},
        {"name": "Bad Name", "expression": "count(*)"},
        "nonsense",
    ]
    lake["local"].script = [{"content": "```json\n" + json.dumps({"metrics": drafts}) + "\n```"}]
    r = lake["req"]("POST", "/assistant/metrics", "engineer", json={"table": "gld_sales.orders"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert [(m["name"], m["time_column"], m["dimensions"]) for m in out["metrics"]] == [
        ("orders", "day", ["country"]),
        ("average_order", None, []),
    ]
    assert [x["name"] for x in out["rejected"]] == ["broken", "Bad Name", "nonsense"]
    assert "aggregate" in out["rejected"][0]["reason"] and out["writes"] is False
    prompt = json.dumps(lake["local"].requests[-1]["messages"])
    assert "- amount double" in prompt and "- revenue: SUM" in prompt and "99" not in prompt
    assert [m["name"] for m in lake["req"]("GET", "/metric-definitions", "viewer").json()] == ["revenue"]
    assert lake["req"]("POST", "/assistant/metrics", "analyst", json={"table": "gld_sales.orders"}).status_code == 403
    lake["local"].script = [{"content": "I would suggest revenue."}]
    r = lake["req"]("POST", "/assistant/metrics", "engineer", json={"table": "gld_sales.orders"})
    assert r.status_code == 502 and "list of metrics" in r.json()["detail"]


def test_the_assistant_proposes_a_metric_and_a_change_of_one(lake):
    def ask(text, args):
        import json

        call = {"id": "1", "type": "function", "function": {"name": "propose_metric", "arguments": json.dumps(args)}}
        lake["local"].script = [{"content": "", "tool_calls": [call]}, {"content": "Done."}]
        body = {"messages": [{"role": "user", "content": text}]}
        return lake["req"]("POST", "/assistant/agent", "engineer", json=body).json()

    out = ask("Define a metric for revenue", {**REVENUE, "table": "lakehouse.gld_sales.orders"})
    (new,) = out["proposals"]
    assert new["kind"] == "metric" and new["before"] is None and new["metric"]["table"] == "gld_sales.orders"
    assert lake["req"]("GET", "/metric-definitions", "viewer").json() == []  # only a proposal
    assert _post(lake, **new["metric"]).status_code == 201
    (change,) = ask("Count only Norway in this KPI", {"name": "revenue", "filter": "country = 'NO'"})["proposals"]
    assert change["before"]["name"] == "revenue" and change["metric"]["expression"] == new["metric"]["expression"]
    assert "NO" in change["metric"]["filter"]
    (all_of_it,) = ask("Drop the filter of this KPI", {"name": "revenue", "filter": "none"})["proposals"]  # ADR-0246
    assert all_of_it["before"]["filter"] and not all_of_it["metric"]["filter"]
    wrong = ask("Define a metric", {"name": "x", "table": "gld_sales.orders", "expression": "amount"})
    assert wrong["proposals"] == [] and wrong["steps"][0]["ok"] is False
    ask("Define a metric", {"name": "average", "expression": "avg(amount)", "time_column": "nope"})
    told = str(lake["local"].requests[-1]["messages"][-1])
    assert "average is a new metric and needs table: table is the namespace.table" in told
    assert "To change one that exists, use its name: revenue" in told
    filled = {"filter": "none", "time_column": "None", "goal": {"period": "month", "value": 0}, "unit": ""}  # ADR-0246
    average = {"name": "average", "table": "gld_sales.orders", "expression": "avg(amount)", **filled}
    (plain,) = ask("Define a metric for the average order", average)["proposals"]
    assert [plain["metric"][k] for k in ("time_column", "goal")] == [None, None] and not plain["metric"]["filter"]
    copy = {**REVENUE, "name": "money_in", "goal": {"period": "month", "value": 100}}
    assert ask("Our target for revenue is 100 a month", copy)["proposals"] == []  # the goal belongs on revenue
    told = str(lake["local"].requests[-1]["messages"][-1])
    assert "revenue already measures exactly this. To change it, use the name revenue" in told
    (other,) = ask("Define a metric", {**copy, "expression": "avg(amount)"})["proposals"]
    assert other["before"] is None
    assert _post(lake, **copy).status_code == 201  # a person may
