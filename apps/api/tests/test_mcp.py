"""MCP server (ADR-0025): protocol handshake, role-filtered read-only tools, reader catalog, audit, auth, origin."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from openlakehouse.lakehouse.query import QueryResult, SqlRejected


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.routers import mcp
    from openlakehouse.security import hash_password, issue_token

    get_settings.cache_clear()
    sessions = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer", "admin"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            sessions[role] = issue_token(u)[0]
        db.commit()

    seen = {"catalog_roles": [], "sql": []}

    def fake_list_tables(ns, p, env):
        assert env == "prod"  # MCP reads the prod catalog only (ADR-0034)
        seen["catalog_roles"].append(p.role)
        return [{"namespace": ns, "name": "fct_daily_features", "layer": "gold"}]

    class FakeQueries:
        def execute(self, sql, access, limit, query_id=None, timeout_s=None, params=None, principal=None):
            seen["sql"].append((sql, access, limit))
            seen.setdefault("principals", []).append(principal.username if principal else None)
            from openlakehouse.lakehouse.query import check_allowed

            stype = check_allowed(sql, access)
            return QueryResult(
                query_id=query_id or "q",
                columns=[{"name": "n", "type": "BIGINT"}],
                rows=[[42]],
                row_count=1,
                truncated=False,
                elapsed_ms=3,
                statement_type=stype,
            )

    monkeypatch.setattr(catalog_routes, "list_tables", fake_list_tables)
    monkeypatch.setattr(mcp, "query_service", lambda: FakeQueries())
    client = TestClient(create_app(run_startup=False))
    yield {"client": client, "sessions": sessions, "seen": seen}
    get_settings.cache_clear()


def rpc(env, role, method, params=None, id_=1, headers=None):
    body = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    h = {"Authorization": f"Bearer {env['sessions'][role]}", "Accept": "application/json, text/event-stream"}
    h.update(headers or {})
    return env["client"].post("/api/mcp", json=body, headers=h)


def _audit(action):
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(a.username, a.resource, a.outcome) for a in db.query(AuditEvent).filter_by(action=action).all()]


def test_initialize_negotiates_version_and_advertises_tools(env):
    r = rpc(env, "viewer", "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}})
    assert r.status_code == 200
    res = r.json()["result"]
    assert res["protocolVersion"] == "2025-06-18"
    assert res["capabilities"] == {
        "tools": {"listChanged": False},
        "resources": {"listChanged": False, "subscribe": False},
        "prompts": {"listChanged": False},
    }
    assert res["serverInfo"]["name"] == "openlakehouse"
    # unknown version: the server proposes its latest
    r = rpc(env, "viewer", "initialize", {"protocolVersion": "1999-01-01"})
    assert r.json()["result"]["protocolVersion"] == "2025-11-25"


def test_notifications_get_202_and_no_body(env):
    h = {"Authorization": f"Bearer {env['sessions']['viewer']}"}
    r = env["client"].post("/api/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=h)
    assert r.status_code == 202
    assert r.content == b""


def test_tools_are_filtered_by_role_and_all_read_only(env):
    viewer = {t["name"] for t in rpc(env, "viewer", "tools/list").json()["result"]["tools"]}
    analyst = rpc(env, "analyst", "tools/list").json()["result"]["tools"]
    assert "run_sql" not in viewer and "preview_table" not in viewer
    assert {"list_namespaces", "list_tables", "describe_table", "table_lineage"} <= viewer
    assert {"run_sql", "preview_table"} <= {t["name"] for t in analyst}
    for t in analyst:
        assert t["annotations"]["readOnlyHint"] is True
        assert t["annotations"]["destructiveHint"] is False
        assert t["inputSchema"]["type"] == "object"


def test_viewer_cannot_call_run_sql(env):
    r = rpc(env, "viewer", "tools/call", {"name": "run_sql", "arguments": {"sql": "SELECT 1"}})
    res = r.json()["result"]
    assert res["isError"] is True and "analyst" in res["content"][0]["text"]
    assert env["seen"]["sql"] == []
    assert ("viewer", "run_sql", "denied") in _audit("mcp.tool")


def test_engineer_gets_the_reader_catalog(env):
    r = rpc(env, "engineer", "tools/call", {"name": "list_tables", "arguments": {"namespace": "gld_markets"}})
    res = r.json()["result"]
    assert res["isError"] is False
    assert res["structuredContent"]["tables"][0]["name"] == "fct_daily_features"
    assert env["seen"]["catalog_roles"] == ["analyst"]  # access_for() → read
    assert ("engineer", "list_tables", "allowed") in _audit("mcp.tool")


def test_run_sql_is_read_only_even_for_admin(env):
    ok = rpc(env, "admin", "tools/call", {"name": "run_sql", "arguments": {"sql": "SELECT 42 AS n", "limit": 5}})
    res = ok.json()["result"]
    assert res["isError"] is False and res["structuredContent"]["rows"] == [[42]]
    assert env["seen"]["sql"][-1] == ("SELECT 42 AS n", "read", 5)
    assert env["seen"]["principals"][-1] is not None  # runs as the caller's own catalog principal (ADR-0035)
    bad = rpc(
        env,
        "admin",
        "tools/call",
        {"name": "run_sql", "arguments": {"sql": "INSERT INTO lakehouse.gld_markets.t VALUES (1)"}},
    )
    res = bad.json()["result"]
    assert res["isError"] is True and "read-only" in res["content"][0]["text"]
    assert any(a[0] == "admin" and a[2] == "denied" for a in _audit("mcp.sql"))
    from openlakehouse.db import QueryHistory, session_scope

    with session_scope() as db:
        assert {h.status for h in db.query(QueryHistory).all()} == {"succeeded", "failed"}


@pytest.mark.parametrize("sql", ["COPY (SELECT 1) TO '/tmp/x.csv'", "ATTACH 'x.db'", "INSTALL httpfs"])
def test_run_sql_rejects_escape_hatches(env, sql):
    with pytest.raises(SqlRejected):
        from openlakehouse.lakehouse.query import check_allowed

        check_allowed(sql, "read")
    r = rpc(env, "analyst", "tools/call", {"name": "run_sql", "arguments": {"sql": sql}})
    assert r.json()["result"]["isError"] is True


def test_bad_arguments_and_unknown_tools_are_protocol_errors(env):
    r = rpc(env, "viewer", "tools/call", {"name": "list_tables", "arguments": {"namespace": "Robert'); DROP"}})
    assert r.json()["error"]["code"] == -32602
    r = rpc(env, "viewer", "tools/call", {"name": "list_tables", "arguments": {}})
    assert "missing required" in r.json()["error"]["message"]
    r = rpc(env, "viewer", "tools/call", {"name": "list_tables", "arguments": {"namespace": "a", "x": 1}})
    assert "unknown argument" in r.json()["error"]["message"]
    r = rpc(env, "viewer", "tools/call", {"name": "drop_table", "arguments": {}})
    assert r.json()["error"]["code"] == -32602
    r = rpc(env, "viewer", "resources/subscribe", {"uri": "olh://namespaces"})
    assert r.json()["error"]["code"] == -32601


def test_authentication_is_required(env):
    c = env["client"]
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    r = c.post("/api/mcp", json=body)
    assert r.status_code == 401 and r.headers["www-authenticate"].startswith("Bearer")
    r = c.post("/api/mcp", json=body, headers={"Authorization": "Bearer not-a-token"})
    assert r.status_code == 401


def test_cross_origin_browser_requests_are_refused(env, monkeypatch):
    r = rpc(env, "viewer", "tools/list", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403
    r = rpc(env, "viewer", "tools/list", headers={"Origin": "http://testserver"})
    assert r.status_code == 403  # not even the Host's own origin, unless listed
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_MCP_ALLOWED_ORIGINS", "https://assistant.example, http://testserver")
    get_settings.cache_clear()
    assert rpc(env, "viewer", "tools/list", headers={"Origin": "http://testserver"}).status_code == 200


def test_protocol_version_header_and_batches(env):
    r = rpc(env, "viewer", "ping", headers={"MCP-Protocol-Version": "2020-01-01"})
    assert r.status_code == 400
    h = {"Authorization": f"Bearer {env['sessions']['viewer']}"}
    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]
    r = env["client"].post("/api/mcp", json=batch, headers=h)
    assert [m["id"] for m in r.json()] == [1, 2]
    assert env["client"].post("/api/mcp", content=b"{", headers=h).json()["error"]["code"] == -32700


def test_get_is_405_and_disabled_server_is_404(env, monkeypatch):
    assert env["client"].get("/api/mcp").status_code == 405
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_MCP_ENABLED", "false")
    get_settings.cache_clear()
    assert rpc(env, "viewer", "ping").status_code == 404


def test_resources_are_listed_and_read_through_the_tools(env):
    uris = {r["uri"] for r in rpc(env, "viewer", "resources/list").json()["result"]["resources"]}
    assert {"olh://namespaces", "olh://pipelines"} <= uris
    templates = rpc(env, "viewer", "resources/templates/list").json()["result"]["resourceTemplates"]
    assert "olh://tables/{namespace}/{table}" in {t["uriTemplate"] for t in templates}
    r = rpc(env, "viewer", "resources/read", {"uri": "olh://namespaces/gld_markets/tables"}).json()["result"]
    (content,) = r["contents"]
    assert content["uri"] == "olh://namespaces/gld_markets/tables" and content["mimeType"] == "application/json"
    assert '"fct_daily_features"' in content["text"]
    # Same role check, reader catalog and audit as the tool.
    assert env["seen"]["catalog_roles"] == ["viewer"]
    assert ("viewer", "list_tables", "allowed") in _audit("mcp.tool")


@pytest.mark.parametrize(
    "uri", ["olh://tables/gld_markets", "olh://tables/../etc/passwd", "olh://tables/GLD/x", "file:///etc/passwd"]
)
def test_unknown_or_malformed_resources_are_not_found(env, uri):
    r = rpc(env, "viewer", "resources/read", {"uri": uri}).json()
    assert r["error"]["code"] == -32002
    assert rpc(env, "viewer", "resources/read", {}).json()["error"]["code"] == -32602


def test_prompts_are_filtered_by_role_and_fill_their_arguments(env):
    viewer = {pr["name"] for pr in rpc(env, "viewer", "prompts/list").json()["result"]["prompts"]}
    analyst = {pr["name"] for pr in rpc(env, "analyst", "prompts/list").json()["result"]["prompts"]}
    assert viewer == {"explore_table"} and analyst == {"explore_table", "answer_with_sql"}
    got = rpc(
        env, "viewer", "prompts/get", {"name": "explore_table", "arguments": {"namespace": "gld_x", "table": "t"}}
    ).json()["result"]
    (msg,) = got["messages"]
    assert msg["role"] == "user" and "lakehouse.gld_x.t" in msg["content"]["text"]
    q = rpc(env, "analyst", "prompts/get", {"name": "answer_with_sql", "arguments": {"question": "Top {x} days?"}})
    assert "Top {x} days?" in q.json()["result"]["messages"][0]["content"]["text"]


@pytest.mark.parametrize(
    ("role", "params"),
    [
        ("viewer", {"name": "answer_with_sql", "arguments": {"question": "q"}}),  # needs analyst
        ("viewer", {"name": "explore_table", "arguments": {"namespace": "gld_x"}}),  # missing table
        ("viewer", {"name": "explore_table", "arguments": {"namespace": "x; DROP", "table": "t"}}),
        ("viewer", {"name": "nope"}),
    ],
)
def test_bad_prompt_requests_are_protocol_errors(env, role, params):
    assert rpc(env, role, "prompts/get", params).json()["error"]["code"] == -32602


def _tool(env, role, name, **args):
    return rpc(env, role, "tools/call", {"name": name, "arguments": args}).json()["result"]


def test_get_run_returns_steps_and_the_last_log_lines(env):
    from openlakehouse.db import PipelineRun, RunLog, session_scope

    with session_scope() as db:
        run = PipelineRun(pipeline="markets_medallion", status="failed", triggered_by="sched", error="boom", params={})
        db.add(run)
        db.flush()
        for i in range(1, 61):
            db.add(
                RunLog(
                    run_id=run.id,
                    seq=i,
                    level="error" if i == 60 else "info",
                    step="silver",
                    message=f"line {i}" + "x" * 900 * (i == 60),
                )
            )
        db.commit()
        rid = run.id
    out = _tool(env, "viewer", "get_run", run_id=rid, log_lines=5)
    assert out["isError"] is False
    data = out["structuredContent"]
    assert data["run"]["status"] == "failed" and data["run"]["error"] == "boom"
    assert [entry["seq"] for entry in data["logs"]] == [56, 57, 58, 59, 60]
    assert len(data["logs"][-1]["message"]) == 500  # long lines are cut
    missing = _tool(env, "viewer", "get_run", run_id="nope")
    assert missing["isError"] is True and "not found" in missing["content"][0]["text"].lower()


def test_profile_table_is_for_analysts_and_uses_the_reader(env, monkeypatch):
    from openlakehouse.routers import catalog as catalog_routes

    seen = []

    def fake_profile(ns, table, p, environment):
        seen.append((ns, table, p.role, environment))
        return {"row_count": 3, "columns": [{"name": "x", "type": "BIGINT", "null_count": 0, "min": "1", "max": "3"}]}

    monkeypatch.setattr(catalog_routes, "profile", fake_profile)
    assert "profile_table" not in {t["name"] for t in rpc(env, "viewer", "tools/list").json()["result"]["tools"]}
    assert _tool(env, "viewer", "profile_table", namespace="gld_x", table="t")["isError"] is True
    out = _tool(env, "engineer", "profile_table", namespace="gld_x", table="t")
    assert out["structuredContent"]["row_count"] == 3
    assert seen == [("gld_x", "t", "analyst", "prod")]  # engineers read through the reader catalog too


# ---- protocol revision 2026-07-28 (ADR-0053) -------------------------------------------------------------------------

MODERN = "2026-07-28"
_CLIENT = {"name": "test-client", "version": "1.0"}


def modern(env, role, method, params=None, id_=1, headers=None, meta=None):
    """A stateless 2026-07-28 request: version and capabilities in ``_meta``, routing headers that repeat the body."""
    body_params = dict(params or {})
    body_params["_meta"] = (
        meta
        if meta is not None
        else {
            "io.modelcontextprotocol/protocolVersion": MODERN,
            "io.modelcontextprotocol/clientCapabilities": {},
            "io.modelcontextprotocol/clientInfo": _CLIENT,
        }
    )
    h = {"MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    name = body_params.get("uri") if method == "resources/read" else body_params.get("name")
    if method in ("tools/call", "prompts/get", "resources/read") and name is not None:
        h["Mcp-Name"] = name
    h.update(headers or {})
    return rpc(env, role, method, body_params, id_=id_, headers={k: v for k, v in h.items() if v is not None})


def test_modern_clients_discover_the_server_without_a_handshake(env):
    r = modern(env, "viewer", "server/discover")
    assert r.status_code == 200
    res = r.json()["result"]
    assert res["supportedVersions"][0] == MODERN and "2025-11-25" in res["supportedVersions"]
    assert res["capabilities"]["tools"] == {"listChanged": False}
    assert res["resultType"] == "complete"
    assert res["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "openlakehouse"
    assert res["cacheScope"] == "private" and res["ttlMs"] > 0
    assert "lakehouse" in res["instructions"]
    # A legacy request for server/discover is unknown, and modern requests have no initialize or ping.
    assert rpc(env, "viewer", "server/discover").json()["error"]["code"] == -32601
    for method in ("initialize", "ping"):
        r = modern(env, "viewer", method)
        assert r.status_code == 404 and r.json()["error"]["code"] == -32601


def test_modern_results_carry_type_server_info_and_cache_hints(env):
    tools = modern(env, "analyst", "tools/list").json()["result"]
    assert tools["resultType"] == "complete" and tools["cacheScope"] == "private" and tools["ttlMs"] == 60_000
    names = [t["name"] for t in tools["tools"]]
    assert names == [t["name"] for t in modern(env, "analyst", "tools/list").json()["result"]["tools"]]
    assert "run_sql" in names
    call = modern(env, "analyst", "tools/call", {"name": "run_sql", "arguments": {"sql": "SELECT 42 AS n"}})
    res = call.json()["result"]
    assert res["isError"] is False and res["resultType"] == "complete"
    assert res["_meta"]["io.modelcontextprotocol/serverInfo"]["version"]
    assert "ttlMs" not in res  # tool results are not cacheable
    read = modern(env, "viewer", "resources/read", {"uri": "olh://namespaces/gld_markets/tables"}).json()["result"]
    assert read["ttlMs"] == 0 and read["cacheScope"] == "private"
    for method in ("prompts/list", "resources/list", "resources/templates/list"):
        assert modern(env, "viewer", method).json()["result"]["cacheScope"] == "private"


def test_modern_requests_must_carry_their_meta(env):
    base = {"io.modelcontextprotocol/protocolVersion": MODERN, "io.modelcontextprotocol/clientCapabilities": {}}
    # no clientCapabilities
    r = modern(env, "viewer", "tools/list", meta={"io.modelcontextprotocol/protocolVersion": MODERN})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32602
    # bad clientInfo
    r = modern(env, "viewer", "tools/list", meta={**base, "io.modelcontextprotocol/clientInfo": "x"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32602
    # clientInfo is optional
    assert modern(env, "viewer", "tools/list", meta=base).status_code == 200
    # a 2026-07-28 header without _meta in the body
    r = rpc(env, "viewer", "tools/list", headers={"MCP-Protocol-Version": MODERN, "Mcp-Method": "tools/list"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32602


def test_unsupported_versions_name_the_supported_ones(env):
    meta = {"io.modelcontextprotocol/protocolVersion": "2099-01-01", "io.modelcontextprotocol/clientCapabilities": {}}
    r = modern(env, "viewer", "tools/list", meta=meta, headers={"MCP-Protocol-Version": "2099-01-01"})
    assert r.status_code == 400
    err = r.json()["error"]
    assert err["code"] == -32022 and err["data"]["requested"] == "2099-01-01" and MODERN in err["data"]["supported"]
    # _meta names a legacy version: still unsupported for a stateless request
    meta["io.modelcontextprotocol/protocolVersion"] = "2025-11-25"
    r = modern(env, "viewer", "tools/list", meta=meta, headers={"MCP-Protocol-Version": "2025-11-25"})
    assert r.status_code == 400 and r.json()["error"]["code"] == -32022


@pytest.mark.parametrize(
    "headers",
    [
        {"MCP-Protocol-Version": None},
        {"MCP-Protocol-Version": "2025-11-25"},
        {"Mcp-Method": None},
        {"Mcp-Method": "tools/list"},
        {"Mcp-Name": None},
        {"Mcp-Name": "list_namespaces"},
        {"Mcp-Name": "=?base64?bm90IGJhc2U2NA?="},  # malformed padding
    ],
)
def test_routing_headers_must_match_the_body(env, headers):
    r = modern(env, "analyst", "tools/call", {"name": "run_sql", "arguments": {"sql": "SELECT 1"}}, headers=headers)
    assert r.status_code == 400 and r.json()["error"]["code"] == -32020
    assert env["seen"]["sql"] == []  # nothing ran


def test_base64_header_values_are_decoded(env):
    import base64

    uri = "olh://namespaces/gld_markets/tables"
    sentinel = "=?base64?" + base64.b64encode(uri.encode()).decode() + "?="
    r = modern(env, "viewer", "resources/read", {"uri": uri}, headers={"Mcp-Name": sentinel})
    assert r.status_code == 200 and "fct_daily_features" in r.json()["result"]["contents"][0]["text"]


def test_modern_errors_follow_the_new_codes(env):
    r = modern(env, "viewer", "resources/read", {"uri": "olh://nope"})
    assert r.status_code == 200 and r.json()["error"]["code"] == -32602  # was -32002
    r = modern(env, "viewer", "tools/frobnicate")
    assert r.status_code == 404 and r.json()["error"]["code"] == -32601
    h = {"Authorization": f"Bearer {env['sessions']['viewer']}"}
    batch = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/list",
            "params": {
                "_meta": {
                    "io.modelcontextprotocol/protocolVersion": MODERN,
                    "io.modelcontextprotocol/clientCapabilities": {},
                }
            },
        }
    ]
    assert env["client"].post("/api/mcp", json=batch, headers=h).status_code == 400


def test_legacy_clients_keep_working_beside_modern_ones(env):
    r = rpc(env, "viewer", "initialize", {"protocolVersion": MODERN})
    assert r.json()["result"]["protocolVersion"] == "2025-11-25"  # initialize only negotiates legacy versions
    res = rpc(env, "viewer", "tools/list", headers={"MCP-Protocol-Version": "2025-11-25"}).json()["result"]
    assert "resultType" not in res and "ttlMs" not in res
    assert rpc(env, "viewer", "resources/read", {"uri": "olh://nope"}).json()["error"]["code"] == -32002
