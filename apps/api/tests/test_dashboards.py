"""Dashboards (ADR-0020): parameter typing/binding, the widget SQL guard, RBAC, caching, templates and scheduled
refresh — against a SQLite control plane and a local DuckDB standing in for the lakehouse catalog."""

from __future__ import annotations

import datetime as dt
import time

import duckdb
import pytest
from fastapi.testclient import TestClient
from openlakehouse import dashboards as dash
from openlakehouse.dashboards import DashboardError, ParamDef, coerce, resolve_params
from openlakehouse.lakehouse.query import QueryService, SqlRejected
from openlakehouse.security import Principal

INJECTION = "AAA' OR '1'='1"


# ------------------------------------------------------------------ parameters and SQL guard (pure)


def test_parameters_are_typed_and_validated():
    defs = dash.parse_params(
        [
            {"name": "symbol", "type": "string", "default": ""},
            {"name": "start", "type": "date", "default": "2024-01-01"},
            {"name": "n", "type": "integer", "default": 5},
            {"name": "region", "type": "string", "default": "eu", "options": ["eu", "us"]},
        ]
    )
    v = resolve_params(defs, {"symbol": INJECTION, "n": "7"})
    assert v == {"symbol": INJECTION, "start": dt.date(2024, 1, 1), "n": 7, "region": "eu"}
    for bad in ({"start": "2024-13-01"}, {"n": 1.5}, {"n": True}, {"region": "apac"}, {"symbol": "x" * 201}):
        with pytest.raises(DashboardError):
            resolve_params(defs, bad)
    with pytest.raises(DashboardError, match="unknown parameters"):
        resolve_params(defs, {"symbol; DROP": "x"})
    with pytest.raises(DashboardError):
        coerce(ParamDef(name="s", type="string"), "line\nbreak")
    with pytest.raises(ValueError):
        ParamDef(name="Bad-Name")
    with pytest.raises(DashboardError, match="unique"):
        dash.parse_params([{"name": "a"}, {"name": "a"}])
    assert dash.params_key({"a": 1, "b": dt.date(2024, 1, 1)}) == dash.params_key({"b": dt.date(2024, 1, 1), "a": 1})


@pytest.mark.parametrize("access", ["read", "write"])
@pytest.mark.parametrize(
    "sql",
    [
        "CREATE TABLE lakehouse.sbx_x.t AS SELECT 1 AS a",
        "INSERT INTO lakehouse.sbx_x.t VALUES (1)",
        "DROP TABLE lakehouse.sbx_x.t",
        "SELECT 1; DROP TABLE lakehouse.sbx_x.t",
        "EXPLAIN SELECT 1",
        "ATTACH 'x.db' AS y",
        "SELECT * FROM lakehouse.gld_markets.fct_daily_features WHERE symbol = $undeclared",
    ],
)
def test_widget_sql_must_be_one_read_only_select(sql, access):
    with pytest.raises(SqlRejected):
        dash.check_widget_sql(sql, "duckdb", access, {"symbol"})


def test_widget_sql_select_with_declared_parameters_passes():
    dash.check_widget_sql("SELECT $symbol AS s, '$not_a_param' AS literal", "duckdb", "read", {"symbol"})
    assert dash.referenced_params("SELECT $a, '$b', \"$c\" FROM t", "trino") == {"a"}


@pytest.mark.parametrize(
    "chart",
    [
        {"type": "line", "y": ["close"]},  # no x
        {"type": "bar", "x": "d"},  # no y
        {"type": "kpi"},
        {"type": "map", "x": "a", "y": ["b", "c"]},  # one colour, one value
        {"type": "map", "x": "a", "y": ["b"], "places": "moons"},
        {"type": "map", "x": "a", "y": ["b"], "middle": float("nan")},
        {"type": "pie", "x": "a", "y": ["b"]},
        {"type": "table", "aggregation": "median"},
    ],
)
def test_chart_spec_validation(chart):
    with pytest.raises(ValueError):
        dash.ChartSpec.model_validate(chart)


def test_a_map_can_say_where_its_two_colours_meet():
    chart = {"type": "map", "x": "a", "y": ["b"], "middle": 100}
    assert dash.ChartSpec.model_validate(chart).middle == 100
    assert dash.ChartSpec.model_validate({"type": "table"}).middle is None


def test_position_must_fit_the_grid():
    with pytest.raises(ValueError):
        dash.Position(x=8, w=6)
    assert dash.Position(x=6, w=6).model_dump() == {"x": 6, "y": 0, "w": 6, "h": 4}


# ------------------------------------------------------------------ API


FEATURES = [
    ("AAA", dt.date(2024, 1, 2), 10.0, 0.01, 0.2),
    ("AAA", dt.date(2024, 1, 3), 10.5, 0.05, 0.21),
    ("BBB", dt.date(2024, 1, 2), 20.0, -0.02, 0.3),
    ("BBB", dt.date(2024, 1, 3), 19.0, -0.05, 0.31),
    ("CCC", dt.date(2024, 2, 1), 5.0, 0.0, None),
]


class _LocalEngine:
    def __init__(self, con):
        self.con = con

    def cursor(self):
        return self.con.cursor()


@pytest.fixture
def lake(monkeypatch):
    con = duckdb.connect(":memory:")
    con.execute("ATTACH ':memory:' AS lakehouse")
    con.execute("CREATE SCHEMA lakehouse.gld_markets")
    con.execute(
        "CREATE TABLE lakehouse.gld_markets.fct_daily_features "
        "(symbol VARCHAR, trade_date DATE, close DOUBLE, ret_1d DOUBLE, vol_20d DOUBLE)"
    )
    con.executemany("INSERT INTO lakehouse.gld_markets.fct_daily_features VALUES (?, ?, ?, ?, ?)", FEATURES)
    svc = QueryService()
    monkeypatch.setattr(svc, "_engine", lambda access, environment="prod": _LocalEngine(con))
    monkeypatch.setattr(dash, "query_service", lambda: svc)
    yield con
    con.close()


@pytest.fixture
def client(control_db, lake):
    from openlakehouse.main import create_app
    from openlakehouse.security import current_principal

    with control_db.session_scope() as s:
        for name, role in (("eng", "engineer"), ("ana", "analyst"), ("ana2", "analyst"), ("view", "viewer")):
            s.add(control_db.User(id=name, username=name, role=role, password_hash="x"))  # noqa: S106 — not a credential
        s.commit()
    app = create_app(run_startup=False)
    who = {"p": Principal("ana", "ana", "analyst")}
    app.dependency_overrides[current_principal] = lambda: who["p"]
    tc = TestClient(app)

    def as_(name: str, role: str) -> TestClient:
        who["p"] = Principal(name, name, role)
        return tc

    tc.as_ = as_
    return tc


WIDGETS = [
    {
        "title": "Rows",
        "sql": "SELECT count(*) AS n FROM lakehouse.gld_markets.fct_daily_features "
        "WHERE ($symbol = '' OR symbol = $symbol)",
        "chart": {"type": "kpi", "y": ["n"]},
        "position": {"x": 0, "y": 0, "w": 3, "h": 2},
    },
    {
        "title": "Close",
        "sql": "SELECT trade_date, symbol, close FROM lakehouse.gld_markets.fct_daily_features "
        "WHERE ($symbol = '' OR symbol = $symbol) ORDER BY 1, 2",
        "chart": {"type": "line", "x": "trade_date", "y": ["close"], "series": "symbol"},
        "position": {"x": 0, "y": 2, "w": 12, "h": 4},
    },
]
PARAMS = [{"name": "symbol", "type": "string", "default": ""}]


def _create(tc, **kw):
    r = tc.post("/api/dashboards", json={"name": "Markets", "parameters": PARAMS, "widgets": WIDGETS, **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_crud_and_permissions(client):
    d = _create(client.as_("ana", "analyst"))
    assert d["can_edit"] and len(d["widgets"]) == 2 and d["created_by"] == "ana"

    v = client.as_("view", "viewer")
    assert v.get("/api/dashboards").json()[0]["can_edit"] is False
    assert v.get(f"/api/dashboards/{d['id']}").status_code == 200
    assert v.patch(f"/api/dashboards/{d['id']}", json={"name": "x"}).status_code == 403
    assert v.post(f"/api/dashboards/{d['id']}/refresh", json={}).status_code == 403
    assert v.post("/api/dashboards", json={"name": "mine"}).status_code == 403
    assert v.delete(f"/api/dashboards/{d['id']}").status_code == 403

    other = client.as_("ana2", "analyst")
    assert other.patch(f"/api/dashboards/{d['id']}", json={"name": "x"}).status_code == 403
    assert other.post(f"/api/dashboards/{d['id']}/widgets", json=WIDGETS[0]).status_code == 403
    assert other.post(f"/api/dashboards/{d['id']}/refresh", json={}).status_code == 200  # running = own role

    eng = client.as_("eng", "engineer")
    r = eng.patch(f"/api/dashboards/{d['id']}", json={"name": "Markets (edited)", "description": "by eng"})
    assert r.status_code == 200 and r.json()["name"] == "Markets (edited)"
    w = r.json()["widgets"][0]
    r = eng.patch(f"/api/dashboards/{d['id']}/widgets/{w['id']}", json={"chart": {"type": "table"}})
    assert r.status_code == 200 and r.json()["widgets"][0]["chart"]["type"] == "table"
    assert eng.delete(f"/api/dashboards/{d['id']}/widgets/{w['id']}").status_code == 204
    assert len(eng.get(f"/api/dashboards/{d['id']}").json()["widgets"]) == 1

    ana = client.as_("ana", "analyst")
    assert ana.delete(f"/api/dashboards/{d['id']}").status_code == 204
    assert ana.get(f"/api/dashboards/{d['id']}").status_code == 404


def test_refresh_matches_direct_sql_and_is_cached(client, lake):
    d = _create(client.as_("ana", "analyst"))
    r = client.post(f"/api/dashboards/{d['id']}/refresh", json={})
    assert r.status_code == 200, r.text
    res = r.json()["results"]
    kpi, line = (res[w["id"]] for w in d["widgets"])
    assert kpi["status"] == "ok" and kpi["rows"] == [[5]] and kpi["refreshed_by"] == "ana"
    direct = lake.execute(
        "SELECT trade_date, symbol, close FROM lakehouse.gld_markets.fct_daily_features ORDER BY 1, 2"
    )
    assert line["rows"] == [[r[0].isoformat(), r[1], r[2]] for r in direct.fetchall()]
    assert r.json()["last_refreshed_at"] is not None

    # Not forced and still fresh → served from the cache.
    again = client.post(f"/api/dashboards/{d['id']}/refresh", json={"force": False}).json()["results"]
    assert all(v["cached"] for v in again.values())
    # Viewers read cached results (no SQL is run for them).
    cached = client.as_("view", "viewer").get(f"/api/dashboards/{d['id']}/results").json()
    assert cached["results"][d["widgets"][0]["id"]]["rows"] == [[5]]
    # Parameters select a different cache entry.
    one = client.as_("view", "viewer").get(f"/api/dashboards/{d['id']}/results", params={"params": '{"symbol":"AAA"}'})
    assert one.json()["results"] == {}
    aaa = client.as_("ana", "analyst").post(f"/api/dashboards/{d['id']}/refresh", json={"params": {"symbol": "AAA"}})
    assert aaa.json()["results"][d["widgets"][0]["id"]]["rows"] == [[2]]


def test_parameter_injection_is_harmless(client, lake):
    d = _create(client.as_("ana", "analyst"))
    for payload in (INJECTION, "x'; DROP TABLE lakehouse.gld_markets.fct_daily_features; --", "$symbol"):
        r = client.post(f"/api/dashboards/{d['id']}/refresh", json={"params": {"symbol": payload}})
        assert r.status_code == 200
        kpi = r.json()["results"][d["widgets"][0]["id"]]
        assert kpi["status"] == "ok" and kpi["rows"] == [[0]]
    assert lake.execute("SELECT count(*) FROM lakehouse.gld_markets.fct_daily_features").fetchone() == (5,)
    assert client.post(f"/api/dashboards/{d['id']}/refresh", json={"params": {"nope": 1}}).status_code == 422


def test_writes_are_rejected_at_save_and_at_refresh(client, control_db):
    ctas = "CREATE TABLE lakehouse.gld_markets.stolen AS SELECT * FROM lakehouse.gld_markets.fct_daily_features"
    for who, role in (("ana", "analyst"), ("eng", "engineer")):
        tc = client.as_(who, role)
        r = tc.post("/api/dashboards", json={"name": "bad", "widgets": [{"title": "w", "sql": ctas}]})
        assert r.status_code == 422 and "rejected" in r.text

    eng = client.as_("eng", "engineer")
    sq = eng.post("/api/sql/saved", json={"name": "rows", "sql": "SELECT 1 AS n"}).json()
    d = eng.post(
        "/api/dashboards",
        json={"name": "eng board", "widgets": [{"title": "n", "saved_query_id": sq["id"], "chart": {"type": "table"}}]},
    ).json()
    bad = eng.post("/api/sql/saved", json={"name": "ctas", "sql": ctas}).json()
    r = eng.post(f"/api/dashboards/{d['id']}/widgets", json={"title": "x", "saved_query_id": bad["id"]})
    assert r.status_code == 422
    # The owner changes the saved query behind the widget into a write: the next refresh rejects it, for an
    # analyst (whose role could not write anyway) and for the engineer (dashboards are read-only for everyone).
    assert eng.patch(f"/api/sql/saved/{sq['id']}", json={"sql": ctas}).status_code == 200
    for who, role in (("ana", "analyst"), ("eng", "engineer")):
        res = client.as_(who, role).post(f"/api/dashboards/{d['id']}/refresh", json={}).json()["results"]
        (only,) = res.values()
        assert only["status"] == "rejected" and "SELECT" in only["error"]
    with control_db.session_scope() as s:
        from sqlalchemy import select

        denied = s.scalars(
            select(control_db.AuditEvent).where(
                control_db.AuditEvent.action == "dashboard.refresh", control_db.AuditEvent.outcome == "denied"
            )
        ).all()
        assert {e.username for e in denied} >= {"ana", "eng"}
    assert client.as_("ana", "analyst").patch(f"/api/sql/saved/{sq['id']}", json={"sql": "SELECT 2"}).status_code == 403


def test_template_is_created_on_demand(client):
    tc = client.as_("ana", "analyst")
    assert tc.get("/api/dashboards").json() == []
    tpl = tc.get("/api/dashboard-templates").json()
    assert [t["name"] for t in tpl] == [
        "weather-overview",
        "companies-overview",
        "countries",
        "interest-rates",
        "national-debt",
        "government-budget",
        "european-economies",
        "electricity",
        "central-banks",
        "us-banks",
        "house-prices",
        "foreign-holders",
        "government-grants",
        "government-contracts",
        "complaints",
        "hedge-funds",
        "economic-outlook",
        "storms-and-earthquakes",
        "us-counties",
        "emissions",
        "currencies",
        "credit",
        "flights",
        "small-business-loans",
        "medicare",
        "elections",
        "road-safety",
        "air-quality",
        "moves-and-incomes",
        "colleges",
        "us-health",
        "us-regulations",
        "ai-models",
        "county-profiles",
        "climate",
        "us-jobs",
        "us-homes",
        "us-nonprofits",
        "football",
        "conflicts",
        "refugees",
        "medicine-prices",
        "how-americans-live",
        "security-flaws",
        "market-stress",
        "exoplanets",
        "mortgages",
        "occupations",
        "government-cash",
        "foods",
        "hurricanes",
        "borders",
        "wealth",
        "space",
        "population",
        "planet",
        "state-profiles",
        "country-profiles",
        "company-profiles",
        "fund-holdings",
        "insider-trades",
        "private-offerings",
        "stock-trading",
        "farm-goods",
        "food-and-prices",
        "commodities-overview",
        "futures-positions",
        "crypto-overview",
        "markets-overview",
    ]
    d = tc.post("/api/dashboard-templates/markets-overview", json={"project": "research"}).json()
    assert d["name"] == "Markets overview" and d["template"] == "markets-overview" and len(d["widgets"]) == 7
    kinds = [w["chart"]["type"] for w in d["widgets"]]
    assert kinds.count("kpi") == 4 and "line" in kinds and "bar" in kinds and "table" in kinds
    res = tc.post(f"/api/dashboards/{d['id']}/refresh", json={}).json()["results"]
    assert {v["status"] for v in res.values()} == {"ok"}, res
    assert client.as_("view", "viewer").post("/api/dashboard-templates/markets-overview").status_code == 403
    assert client.as_("ana", "analyst").post("/api/dashboard-templates/nope").status_code == 404


@pytest.mark.parametrize("name", list(dash.TEMPLATES))
def test_every_template_makes_a_dashboard(client, name):
    r = client.as_("ana", "analyst").post(f"/api/dashboard-templates/{name}")
    assert r.status_code in (200, 201), r.text
    assert len(r.json()["widgets"]) == len(dash.TEMPLATES[name]["widgets"])


def test_scheduled_refresh_runs_as_the_owner(client, control_db):
    d = _create(client.as_("ana", "analyst"), refresh_cron="*/5 * * * *")
    assert d["next_refresh_at"] is not None
    assert client.patch(f"/api/dashboards/{d['id']}", json={"refresh_cron": "not a cron"}).status_code == 422
    with control_db.session_scope() as s:
        row = s.get(control_db.Dashboard, d["id"])
        row.next_refresh_at = control_db.utcnow() - dt.timedelta(minutes=1)
        s.commit()
    assert dash.fire_due_refreshes() == [d["id"]]
    deadline = time.time() + 20
    while time.time() < deadline:
        res = client.as_("view", "viewer").get(f"/api/dashboards/{d['id']}/results").json()["results"]
        if res:
            break
        time.sleep(0.1)
    assert res[d["widgets"][0]["id"]]["refreshed_by"] == "ana" and res[d["widgets"][0]["id"]]["rows"] == [[5]]
    with control_db.session_scope() as s:
        assert s.get(control_db.Dashboard, d["id"]).next_refresh_at > control_db.utcnow().replace(tzinfo=None)
    assert dash.fire_due_refreshes() == []  # not due again yet
