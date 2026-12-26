"""MCP write tools as approval requests (ADR-0052): opt-in, OAuth-connected people only, mcp:write step-up,
checked when made, nothing happens until the requester approves in the workspace, approval runs as them."""

from __future__ import annotations

from datetime import timedelta

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient
from test_oauth import CLIENT_ID, approve, auth, code_of, exchange, params


class FakePipeline:
    name = "daily_prices"

    def resolve_params(self, p):
        unknown = set(p or {}) - {"days"}
        if unknown:
            raise ValueError(f"unknown params {sorted(unknown)}")
        return {"days": 1, **(p or {})}


class FakeRunner:
    def __init__(self):
        self.pipelines = {"daily_prices": FakePipeline()}
        self.submitted = []

    def submit(self, name, params, user, **kw):
        from openlakehouse.db import PipelineRun, session_scope

        if name not in self.pipelines:
            raise KeyError(name)
        self.submitted.append((name, params, user))
        with session_scope() as db:
            run = PipelineRun(pipeline=name, params=params, triggered_by=user)
            db.add(run)
            db.commit()
            return run.id


@pytest.fixture
def env(control_db, monkeypatch, tmp_path):
    from openlakehouse import oauth
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.pipelines import runner as runner_mod
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.routers import orchestration
    from openlakehouse.routers import pipelines as pipeline_routes
    from openlakehouse.security import hash_password, issue_token
    from pyiceberg.catalog.sql import SqlCatalog

    monkeypatch.setenv("OLH_MCP_WRITE_TOOLS", "true")
    get_settings.cache_clear()
    oauth.clear_cache()
    docs = {
        CLIENT_ID: {
            "client_id": CLIENT_ID,
            "client_name": "Example Agent",
            "redirect_uris": ["http://127.0.0.1/callback"],
        }
    }
    monkeypatch.setattr(oauth, "fetch_metadata_document", lambda url: (docs[url], 300.0))
    fake = FakeRunner()
    monkeypatch.setattr(runner_mod, "runner", lambda: fake)
    monkeypatch.setattr(pipeline_routes, "runner", lambda: fake)
    monkeypatch.setattr(orchestration, "runner", lambda: fake)
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("gld_markets")
    data = pa.table({"symbol": ["AAA"], "close_usd": [10.5]})
    cat.create_table("gld_markets.daily_close", schema=data.schema).append(data)
    monkeypatch.setattr(catalog_routes, "principal_catalog", lambda p, env="prod", access=None: cat)
    sessions = {}
    with session_scope() as db:
        for name, role in (("ana", "engineer"), ("vic", "viewer"), ("eve", "engineer")):
            u = User(username=name, display_name=name, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            sessions[name] = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))
    yield {"client": client, "sessions": sessions, "runner": fake, "cat": cat}
    oauth.clear_cache()
    get_settings.cache_clear()


def connect(env, user="ana", scope="mcp mcp:write"):
    r = exchange(env, code_of(approve(env, user, scope=scope)))
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def mcp(env, token, method, params_=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method}
    if params_ is not None:
        body["params"] = params_
    return env["client"].post(
        "/api/mcp", json=body, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"}
    )


def tool(env, token, tool_name, /, **args):
    r = mcp(env, token, "tools/call", {"name": tool_name, "arguments": args})
    assert r.status_code == 200, r.text
    return r.json()


def names(env, token):
    return {t["name"] for t in mcp(env, token, "tools/list").json()["result"]["tools"]}


def test_write_tools_are_offered_only_to_oauth_people(env):
    tok = connect(env)
    assert {"request_pipeline_run", "request_table_docs", "get_request"} <= names(env, tok)
    spec = next(t for t in mcp(env, tok, "tools/list").json()["result"]["tools"] if t["name"] == "request_pipeline_run")
    assert spec["annotations"]["readOnlyHint"] is False
    # A session token on /api/mcp (and so the workspace agent) never sees them.
    assert "request_pipeline_run" not in names(env, env["sessions"]["ana"])
    # Viewers see get_request but not the engineer-only request tools.
    vic = connect(env, "vic")
    assert "get_request" in names(env, vic) and "request_pipeline_run" not in names(env, vic)


def test_off_by_default(env, monkeypatch):
    from openlakehouse.config import get_settings

    tok = connect(env)
    monkeypatch.setenv("OLH_MCP_WRITE_TOOLS", "false")
    get_settings.cache_clear()
    assert "request_pipeline_run" not in names(env, tok)
    assert "mcp:write" not in env["client"].get("/.well-known/oauth-authorization-server").json()["scopes_supported"]
    r = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", reason="x")
    assert r["error"]["message"].startswith("Unknown tool")
    redirect = approve(env, scope="mcp mcp:write")
    assert "error=invalid_scope" in redirect


def test_without_write_scope_the_client_is_asked_to_step_up(env):
    tok = connect(env, scope="mcp")
    assert "request_pipeline_run" in names(env, tok)  # listed, so the client knows to ask for more
    r = mcp(
        env,
        tok,
        "tools/call",
        {"name": "request_pipeline_run", "arguments": {"pipeline": "daily_prices", "reason": "x"}},
    )
    assert r.status_code == 403
    www = r.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in www and 'scope="mcp mcp:write"' in www and "resource_metadata=" in www


def test_consent_shows_the_write_scope(env):
    check = env["client"].get("/api/oauth/authorize", params=params(scope="mcp mcp:write"), headers=auth(env))
    assert check.json()["request"]["scope"] == "mcp mcp:write"


def test_pipeline_run_waits_for_the_requesters_approval(env):
    tok = connect(env)
    out = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", params={"days": 3}, reason="prices are stale")
    req = out["result"]["structuredContent"]
    assert req["status"] == "pending" and req["client"] == "Example Agent" and req["requester"] == "ana"
    assert env["runner"].submitted == []  # nothing ran
    c = env["client"]
    listed = c.get("/api/actions", params={"status": "pending"}, headers=auth(env)).json()
    assert [r["id"] for r in listed] == [req["id"]] and listed[0]["reason"] == "prices are stale"
    # Nobody else sees or approves it, and the agent's own token cannot approve.
    assert c.get("/api/actions", headers=auth(env, "eve")).json() == []
    assert c.post(f"/api/actions/{req['id']}/approve", headers=auth(env, "eve")).status_code == 404
    bearer = {"Authorization": f"Bearer {tok}"}
    assert c.post(f"/api/actions/{req['id']}/approve", headers=bearer).status_code == 401
    r = c.post(f"/api/actions/{req['id']}/approve", headers=auth(env))
    assert r.status_code == 200, r.text
    done = r.json()
    assert done["status"] == "approved" and done["result"]["run_id"]
    assert env["runner"].submitted == [("daily_prices", {"days": 3}, "ana")]
    assert c.post(f"/api/actions/{req['id']}/approve", headers=auth(env)).status_code == 409
    status = tool(env, tok, "get_request", request_id=req["id"])["result"]["structuredContent"]
    assert status["status"] == "approved" and status["result"]["run_id"] == done["result"]["run_id"]


def test_requests_are_checked_when_made(env):
    tok = connect(env)
    bad = tool(env, tok, "request_pipeline_run", pipeline="nope", reason="x")["result"]
    assert bad["isError"] and "unknown pipeline" in bad["content"][0]["text"]
    bad = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", params={"rm": 1}, reason="x")["result"]
    assert bad["isError"] and "invalid params" in bad["content"][0]["text"]
    bad = tool(env, tok, "request_table_docs", namespace="gld_markets", table="daily_close", reason="x")["result"]
    assert bad["isError"]
    bad = tool(
        env, tok, "request_table_docs", namespace="gld_markets", table="daily_close", columns={"nope": "x"}, reason="x"
    )["result"]
    assert bad["isError"] and "unknown columns" in bad["content"][0]["text"]
    assert env["client"].get("/api/actions", headers=auth(env)).json() == []


def test_table_docs_change_only_after_approval(env):
    tok = connect(env)
    req = tool(
        env,
        tok,
        "request_table_docs",
        namespace="gld_markets",
        table="daily_close",
        comment="Daily closing prices",
        columns={"close_usd": "Close in USD"},
        reason="documented from lineage",
    )["result"]["structuredContent"]
    tbl = env["cat"].load_table("gld_markets.daily_close")
    assert "comment" not in tbl.properties
    r = env["client"].post(f"/api/actions/{req['id']}/approve", headers=auth(env))
    assert r.status_code == 200 and r.json()["status"] == "approved"
    tbl = env["cat"].load_table("gld_markets.daily_close")
    assert tbl.properties["comment"] == "Daily closing prices"
    assert tbl.schema().find_field("close_usd").doc == "Close in USD"


def test_reject_and_expiry(env, monkeypatch):
    from datetime import UTC, datetime, timedelta

    from openlakehouse.db import ActionRequest, session_scope

    tok = connect(env)
    a = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", reason="one")["result"]["structuredContent"]
    b = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", reason="two")["result"]["structuredContent"]
    r = env["client"].post(f"/api/actions/{a['id']}/reject", headers=auth(env))
    assert r.json()["status"] == "rejected"
    with session_scope() as db:
        db.get(ActionRequest, b["id"]).expires_at = datetime.now(UTC) - timedelta(minutes=1)
        db.commit()
    assert env["client"].post(f"/api/actions/{b['id']}/approve", headers=auth(env)).status_code == 409
    assert tool(env, tok, "get_request", request_id=b["id"])["result"]["structuredContent"]["status"] == "expired"
    assert env["runner"].submitted == []


def test_approval_needs_the_engineer_role_now(env):
    from openlakehouse.db import User, session_scope

    tok = connect(env)
    req = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", reason="x")["result"]["structuredContent"]
    with session_scope() as db:
        db.query(User).filter_by(username="ana").one().role = "analyst"
        db.commit()
    assert env["client"].post(f"/api/actions/{req['id']}/approve", headers=auth(env)).status_code == 403
    assert env["runner"].submitted == []


def test_pending_requests_are_capped(env, monkeypatch):
    from openlakehouse import actions

    monkeypatch.setattr(actions, "MAX_PENDING", 2)
    tok = connect(env)
    for _ in range(2):
        assert not tool(env, tok, "request_pipeline_run", pipeline="daily_prices", reason="x")["result"]["isError"]
    r = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", reason="x")["result"]
    assert r["isError"] and "waiting for approval" in r["content"][0]["text"]


def test_waiting_requests_are_counted_and_never_hidden_behind_newer_ones(env):
    from openlakehouse.db import ActionRequest, session_scope

    c = env["client"]

    def count(user="ana"):
        return c.get("/api/actions/waiting", headers=auth(env, user)).json()["count"]

    tok = connect(env)
    first = _run_req(env, tok)
    assert (count(), count("eve")) == (1, 0)
    with session_scope() as db:
        old = db.get(ActionRequest, first["id"])
        for _ in range(60):  # such as runs that a rule approved
            db.add(
                ActionRequest(
                    requester_id=old.requester_id,
                    requester="ana",
                    client="x",
                    kind="pipeline_run",
                    status="approved",
                    expires_at=old.expires_at,
                )
            )
        db.commit()
    assert [r["id"] for r in c.get("/api/actions?status=pending", headers=auth(env)).json()] == [first["id"]]
    with session_scope() as db:
        db.get(ActionRequest, first["id"]).expires_at -= timedelta(days=30)
        db.commit()
    assert count() == 0
    assert [r["id"] for r in c.get("/api/actions?status=expired", headers=auth(env)).json()] == [first["id"]]


# ---- more request kinds (ADR-0054) -----------------------------------------------------------------------------------


def test_schedule_is_created_only_after_approval(env):
    from openlakehouse.db import Schedule, session_scope

    tok = connect(env)
    req = tool(
        env,
        tok,
        "request_schedule",
        name="prices daily",
        pipeline="daily_prices",
        cron="0 6 * * 1-5",
        timezone="Europe/Stockholm",
        params={"days": 2},
        reason="refresh before the market opens",
    )["result"]["structuredContent"]
    assert req["status"] == "pending" and req["payload"]["next_run_at"]
    with session_scope() as db:
        assert db.query(Schedule).count() == 0
    r = env["client"].post(f"/api/actions/{req['id']}/approve", headers=auth(env))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    with session_scope() as db:
        sc = db.query(Schedule).one()
        assert (sc.name, sc.cron, sc.timezone, sc.params, sc.created_by) == (
            "prices daily",
            "0 6 * * 1-5",
            "Europe/Stockholm",
            {"days": 2},
            "ana",
        )
    assert r.json()["result"]["schedule_id"] == sc.id


@pytest.mark.parametrize(
    ("args", "msg"),
    [
        ({"cron": "every day"}, ""),
        ({"cron": "0 6 * * *", "timezone": "Mars/Base"}, ""),
        ({"cron": "0 6 * * *", "pipeline": "nope"}, "nope"),
        ({"cron": "0 6 * * *", "params": {"rm": 1}}, "rm"),
        ({"cron": "0 6 * * *", "name": "taken"}, "already exists"),
    ],
)
def test_schedule_requests_are_checked_when_made(env, args, msg):
    from openlakehouse.db import Schedule, session_scope

    with session_scope() as db:
        db.add(Schedule(name="taken", pipeline="daily_prices", cron="0 1 * * *", created_by="x"))
        db.commit()
    tok = connect(env)
    full = {"name": "s1", "pipeline": "daily_prices", "reason": "x", **args}
    r = tool(env, tok, "request_schedule", **full)["result"]
    assert r["isError"] and msg in r["content"][0]["text"]
    assert env["client"].get("/api/actions", headers=auth(env)).json() == []


def _model(tests=None, namespace="gld_markets"):
    from openlakehouse.db import Project, SqlModel, session_scope

    with session_scope() as db:
        proj = Project(name="markets", created_by="x")
        db.add(proj)
        db.flush()
        db.add(
            SqlModel(
                project_id=proj.id,
                name="daily_close",
                namespace=namespace,
                sql="SELECT symbol, close_usd FROM lakehouse.slv_markets.prices",
                tests=tests or [{"type": "not_null", "column": "symbol", "warn_only": False}],
                created_by="x",
            )
        )
        db.commit()


def test_model_tests_are_added_only_after_approval(env):
    from openlakehouse.db import SqlModel, session_scope

    _model()
    tok = connect(env)
    listed = tool(env, tok, "list_models")["result"]["structuredContent"]["models"]
    assert listed[0]["output_columns"] == ["symbol", "close_usd"] and listed[0]["project"] == "markets"
    new = [
        {"type": "not_null", "column": "symbol"},  # already there: dropped
        {"type": "unique", "column": "symbol"},
        {"type": "expression", "expression": "close_usd >= 0"},
    ]
    req = tool(env, tok, "request_model_tests", project="markets", model="daily_close", tests=new, reason="guards")
    req = req["result"]["structuredContent"]
    assert [t["type"] for t in req["payload"]["tests"]] == ["unique", "expression"]
    with session_scope() as db:
        assert len(db.query(SqlModel).one().tests) == 1
    r = env["client"].post(f"/api/actions/{req['id']}/approve", headers=auth(env))
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    assert r.json()["result"]["added"] == 2
    with session_scope() as db:
        assert [t["type"] for t in db.query(SqlModel).one().tests] == ["not_null", "unique", "expression"]


@pytest.mark.parametrize(
    ("args", "msg"),
    [
        ({"project": "nope"}, "project"),
        ({"model": "nope"}, "model"),
        ({"tests": [{"type": "unique", "column": "volume"}]}, "not an output column"),
        ({"tests": [{"type": "frobnicate"}]}, "unknown data test type"),
        ({"tests": [{"type": "not_null", "column": "symbol"}]}, "already has"),
        ({"tests": ["x"]}, "must be an object"),
    ],
)
def test_model_test_requests_are_checked_when_made(env, args, msg):
    _model()
    tok = connect(env)
    full = {"project": "markets", "model": "daily_close", "tests": [{"type": "min_rows", "min_rows": 1}], "reason": "x"}
    full.update(args)
    r = tool(env, tok, "request_model_tests", **full)
    if "error" in r:  # argument validation is a protocol error
        assert msg in r["error"]["message"]
    else:
        assert r["result"]["isError"] and msg in r["result"]["content"][0]["text"], r
    assert env["client"].get("/api/actions", headers=auth(env)).json() == []


# ---- new SQL models and dashboards (ADR-0060) ------------------------------------------------------------------------

REVENUE = "SELECT symbol, max(close_usd) AS top FROM {{ ref('daily_close') }} GROUP BY symbol"


@pytest.fixture
def engine(monkeypatch):
    """Stands in for DuckDB, which plans a requested model's SQL (ADR-0073)."""
    from openlakehouse.lakehouse.query import QueryResult, SqlRejected
    from openlakehouse.routers import mcp as mcp_routes

    class Engine:
        def execute(self, sql, access, limit, query_id=None, timeout_s=None, params=None, principal=None):
            assert sql.startswith("EXPLAIN ") and access == "read"
            if "close_eur" in sql:
                raise SqlRejected('Binder Error: Referenced column "close_eur" not found')
            return QueryResult(query_id or "q", [], [], 0, False, 1, "explain")

    monkeypatch.setattr(mcp_routes, "query_service", lambda: Engine())


def test_a_sql_model_is_created_only_after_approval(env, engine):
    from openlakehouse.db import SqlModel, session_scope

    _model()
    tok = connect(env)
    args = {"project": "markets", "name": "top_close", "sql": REVENUE + ";", "description": "Top close"}
    for bad, msg in (
        ({"project": "nope"}, "unknown project"),
        ({"name": "daily_close"}, "already exists"),
        ({"sql": "DROP TABLE x"}, "SELECT"),
        ({"sql": "SELECT * FROM {{ ref('nope') }}"}, "unknown model"),
        ({"sql": "SELECT close_eur FROM lakehouse.gld_markets.daily_close"}, "close_eur"),
    ):
        r = tool(env, tok, "request_sql_model", **{**args, **bad}, reason="x")["result"]
        assert r["isError"] and msg in r["content"][0]["text"], r
    req = tool(env, tok, "request_sql_model", **args, reason="asked for it")["result"]["structuredContent"]
    assert req["status"] == "pending"
    with session_scope() as db:
        assert [m.name for m in db.query(SqlModel)] == ["daily_close"]
    r = env["client"].post(f"/api/actions/{req['id']}/approve", headers=auth(env))
    assert r.json()["status"] == "approved" and r.json()["result"] == {"model": "markets/top_close"}, r.text
    with session_scope() as db:
        m = db.query(SqlModel).filter_by(name="top_close").one()
        assert (m.sql, m.namespace, m.created_by) == (REVENUE, "mdl_markets", "ana")


def test_a_model_name_taken_while_waiting_fails_the_approval(env, engine):
    _model()
    tok = connect(env)
    args = {"project": "markets", "name": "top_close", "sql": REVENUE, "reason": "x"}
    ids = [tool(env, tok, "request_sql_model", **args)["result"]["structuredContent"]["id"] for _ in range(2)]
    states = [env["client"].post(f"/api/actions/{i}/approve", headers=auth(env)).json() for i in ids]
    assert [s["status"] for s in states] == ["approved", "failed"] and "already exists" in states[1]["result"]["error"]


def test_a_model_is_changed_only_after_approval_and_only_if_nobody_else_did(env, engine):
    from openlakehouse.db import SqlModel, session_scope

    def sql_now():
        with session_scope() as db:
            return db.query(SqlModel).filter_by(name="daily_close").one().sql

    _model()
    base = sql_now()
    tok = connect(env)
    new = "SELECT symbol FROM lakehouse.slv_markets.prices"
    args = {"project": "markets", "name": "daily_close", "sql": new, "reason": "the price is not used"}
    for bad, msg in (
        ({"name": "nope"}, "not found"),
        ({"sql": base}, "same as the current SQL"),
        ({"sql": "SELECT close_eur AS symbol FROM lakehouse.slv_markets.prices"}, "close_eur"),
    ):
        r = tool(env, tok, "request_model_edit", **{**args, **bad})["result"]
        assert r["isError"] and msg in r["content"][0]["text"], r
    first, second = (tool(env, tok, "request_model_edit", **args)["result"]["structuredContent"] for _ in range(2))
    assert first["status"] == "pending" and first["payload"]["base_sql"] == base
    assert first["payload"]["removed_columns"] == ["close_usd"] and sql_now() == base
    states = [env["client"].post(f"/api/actions/{x['id']}/approve", headers=auth(env)).json() for x in (first, second)]
    assert states[0]["status"] == "approved" and states[0]["result"] == {"model": "markets/daily_close"}
    assert sql_now() == new
    assert states[1]["status"] == "failed" and "was changed since" in states[1]["result"]["error"]


def test_a_dashboard_is_created_only_after_approval(env, monkeypatch):
    from openlakehouse.lakehouse.query import QueryResult
    from openlakehouse.routers import mcp as mcp_routes

    ran = []

    class FakeQueries:
        def execute(self, sql, access, limit, query_id=None, timeout_s=None, params=None, principal=None):
            ran.append((sql, access, limit, principal.username))
            return QueryResult(
                query_id=query_id or "q",
                columns=[{"name": "n", "type": "BIGINT"}],
                rows=[[42]],
                row_count=1,
                truncated=False,
                elapsed_ms=3,
                statement_type="select",
            )

    monkeypatch.setattr(mcp_routes, "query_service", lambda: FakeQueries())
    tok = connect(env)
    sql = "SELECT count(*) AS n FROM lakehouse.gld_markets.daily_close"
    good = {"title": "Rows", "sql": sql, "chart": "kpi", "y": ["n"]}
    for w, msg in (({**good, "y": ["m"]}, "not columns"), ({**good, "sql": "DROP TABLE x"}, "read-only")):
        r = tool(env, tok, "request_dashboard", name="Prices", widgets=[w], reason="x")["result"]
        assert r["isError"] and msg in r["content"][0]["text"], r
    ran.clear()
    req = tool(env, tok, "request_dashboard", name="Prices", widgets=[good], reason="overview")["result"]
    req = req["structuredContent"]
    assert "42" not in str(req["payload"]) and "rows" not in req["payload"]["widgets"][0]  # no row values leak
    assert ran == [(sql, "read", 1, "ana")] and req["status"] == "pending"
    c = env["client"]
    assert c.get("/api/dashboards", headers=auth(env)).json() == []
    r = c.post(f"/api/actions/{req['id']}/approve", headers=auth(env)).json()
    assert r["status"] == "approved", r
    d = c.get(f"/api/dashboards/{r['result']['dashboard_id']}", headers=auth(env)).json()
    assert (d["name"], d["created_by"], [w["sql"] for w in d["widgets"]]) == ("Prices", "ana", [sql])


# ---- "always allow" rules (ADR-0056) ---------------------------------------------------------------------------------


def _run_req(env, tok, **params):
    out = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", params=params, reason="refresh")
    return out["result"]["structuredContent"]


def _always(env, req_id, user="ana"):
    return env["client"].post(f"/api/actions/{req_id}/approve", json={"always_allow": True}, headers=auth(env, user))


def test_always_allow_approves_the_same_run_from_the_same_app_at_once(env):
    tok = connect(env)
    first = _run_req(env, tok, days=3)
    r = _always(env, first["id"])
    assert r.status_code == 200 and r.json()["status"] == "approved", r.text
    (rule,) = env["client"].get("/api/actions/rules", headers=auth(env)).json()
    assert rule["match"] == {"pipeline": "daily_prices", "params": {"days": 3}} and rule["client"] == "Example Agent"
    again = _run_req(env, tok, days=3)
    assert again["status"] == "approved" and again["result"]["run_id"] and again["result"]["rule_id"] == rule["id"]
    assert len(env["runner"].submitted) == 2 and env["runner"].submitted[1][2] == "ana"
    # Different parameters, or another app connection, still wait for the person.
    assert _run_req(env, tok, days=30)["status"] == "pending"
    assert _run_req(env, connect(env), days=3)["status"] == "pending"
    assert len(env["runner"].submitted) == 2
    assert env["client"].get("/api/actions/rules", headers=auth(env)).json()[0]["uses"] == 1
    assert _audit_names("action.auto_approve") == [("ana",)]  # audited as the person


def _audit_names(action):
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(a.username,) for a in db.query(AuditEvent).filter_by(action=action).all()]


def test_rules_are_rate_limited(env, monkeypatch):
    from openlakehouse import actions

    monkeypatch.setattr(actions, "RULE_PER_HOUR", 1)
    tok = connect(env)
    _always(env, _run_req(env, tok)["id"])
    assert _run_req(env, tok)["status"] == "approved"
    assert _run_req(env, tok)["status"] == "pending"  # over the hourly limit: the person decides
    assert _audit_names("action.auto_approve") == [("ana",)]


def test_disconnecting_the_app_or_removing_the_rule_ends_it(env):
    tok = connect(env)
    _always(env, _run_req(env, tok)["id"])
    (rule,) = env["client"].get("/api/actions/rules", headers=auth(env)).json()
    c = env["client"]
    assert c.delete(f"/api/actions/rules/{rule['id']}", headers=auth(env, "eve")).status_code == 404
    assert c.delete(f"/api/actions/rules/{rule['id']}", headers=auth(env)).status_code == 204
    assert _run_req(env, tok)["status"] == "pending"
    _always(env, _run_req(env, tok)["id"])
    assert len(c.get("/api/actions/rules", headers=auth(env)).json()) == 1
    assert c.delete(f"/api/oauth/grants/{rule['grant_id']}", headers=auth(env)).status_code in (200, 204)
    assert c.get("/api/actions/rules", headers=auth(env)).json() == []


def test_only_pipeline_runs_from_apps_and_current_engineers(env):
    from openlakehouse.db import User, session_scope

    tok = connect(env)
    docs = tool(env, tok, "request_table_docs", namespace="gld_markets", table="daily_close", comment="x", reason="x")[
        "result"
    ]["structuredContent"]
    assert _always(env, docs["id"]).status_code == 422
    _always(env, _run_req(env, tok)["id"])
    with session_scope() as db:
        db.query(User).filter_by(username="ana").one().role = "analyst"
        db.commit()
    # The token carries the person's current role: an analyst cannot request (or be auto-approved) at all.
    r = tool(env, tok, "request_pipeline_run", pipeline="daily_prices", reason="x")
    assert r["error"]["message"].startswith("Unknown tool")  # engineer-only tools are not offered to analysts
    assert len(env["runner"].submitted) == 1
