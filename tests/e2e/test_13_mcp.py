"""MCP server (M7, ADR-0025) against the running stack, through the TLS front door.

* A service-account API token (the way an assistant is meant to connect) completes the MCP handshake and lists
  only the tools its role allows.
* An analyst token queries Gold with run_sql and reads table metadata and lineage.
* Writes are refused for every role, including an engineer token, and the table is unchanged afterwards.
* Calls are audited; a missing or revoked token gets 401.
* Catalog metadata is readable as olh:// resources, and the prompts are filtered by role.
* A stateless 2026-07-28 client discovers the server and calls tools without a handshake.
"""

from __future__ import annotations

import json
import uuid

import httpx

from .conftest import API, Api

MCP = f"{API}/mcp"
GOLD_NS, GOLD_TABLE = "gld_markets", "fct_daily_features"


class Mcp:
    def __init__(self, token: str) -> None:
        self.c = httpx.Client(
            timeout=120,
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"},
        )
        self.n = 0

    def rpc(self, method: str, params: dict | None = None) -> dict:
        self.n += 1
        body = {"jsonrpc": "2.0", "id": self.n, "method": method}
        if params is not None:
            body["params"] = params
        r = self.c.post(MCP, json=body)
        assert r.status_code == 200, r.text
        return r.json()

    def init(self) -> dict:
        res = self.rpc(
            "initialize",
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "e2e", "version": "0"}},
        )["result"]
        r = self.c.post(MCP, json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        assert r.status_code == 202
        return res

    def call(self, tool: str, /, **args) -> dict:
        return self.rpc("tools/call", {"name": tool, "arguments": args})["result"]


def _token(api: Api, suffix: str, role: str) -> tuple[str, str]:
    name = f"e2e-mcp-{role}-{suffix}-{uuid.uuid4().hex[:6]}"
    acc = api.ok("POST", "/service-accounts", json={"name": name, "description": "e2e"})["id"]
    t = api.ok("POST", f"/service-accounts/{acc}/tokens", json={"name": "mcp", "role": role})
    return t["token"], t["id"]


def test_handshake_and_role_filtered_tools(users, suffix):
    viewer = Mcp(_token(users["engineer"], suffix, "viewer")[0])
    info = viewer.init()
    assert info["serverInfo"]["name"] == "openlakehouse"
    assert info["protocolVersion"] == "2025-06-18"
    names = {t["name"] for t in viewer.rpc("tools/list")["result"]["tools"]}
    assert {"list_namespaces", "list_tables", "describe_table", "table_lineage"} <= names
    assert "run_sql" not in names
    denied = viewer.call("run_sql", sql="SELECT 1")
    assert denied["isError"] is True


def test_analyst_explores_and_queries_gold(users, suffix):
    m = Mcp(_token(users["engineer"], suffix, "analyst")[0])
    m.init()
    namespaces = {n["name"] for n in m.call("list_namespaces")["structuredContent"]["namespaces"]}
    assert GOLD_NS in namespaces
    tables = {t["name"] for t in m.call("list_tables", namespace=GOLD_NS)["structuredContent"]["tables"]}
    assert GOLD_TABLE in tables
    desc = m.call("describe_table", namespace=GOLD_NS, table=GOLD_TABLE)
    assert desc["isError"] is False, desc
    q = m.call("run_sql", sql=f"SELECT count(*) AS n FROM lakehouse.{GOLD_NS}.{GOLD_TABLE}")
    assert q["isError"] is False, q
    assert q["structuredContent"]["rows"][0][0] > 0
    lineage = m.call("table_lineage", namespace=GOLD_NS, table=GOLD_TABLE)["structuredContent"]
    assert any(e["target"] == f"{GOLD_NS}.{GOLD_TABLE}" for e in lineage["edges"])
    preview = m.call("preview_table", namespace=GOLD_NS, table=GOLD_TABLE, limit=3)["structuredContent"]
    assert preview["row_count"] == 3


def test_resources_and_prompts(users, suffix):
    m = Mcp(_token(users["engineer"], suffix, "viewer")[0])
    caps = m.init()["capabilities"]
    assert "resources" in caps and "prompts" in caps
    uri = f"olh://tables/{GOLD_NS}/{GOLD_TABLE}"
    (content,) = m.rpc("resources/read", {"uri": uri})["result"]["contents"]
    assert content["uri"] == uri and GOLD_TABLE in content["text"]
    lineage = m.rpc("resources/read", {"uri": uri + "/lineage"})["result"]["contents"][0]["text"]
    assert f"{GOLD_NS}.{GOLD_TABLE}" in lineage
    assert m.rpc("resources/read", {"uri": f"olh://tables/{GOLD_NS}/no_such_table"})["error"]["code"] == -32002
    prompts = {p["name"] for p in m.rpc("prompts/list")["result"]["prompts"]}
    assert prompts == {"explore_table"}  # answer_with_sql needs analyst
    got = m.rpc("prompts/get", {"name": "explore_table", "arguments": {"namespace": GOLD_NS, "table": GOLD_TABLE}})
    assert f"lakehouse.{GOLD_NS}.{GOLD_TABLE}" in got["result"]["messages"][0]["content"]["text"]


def test_stateless_protocol_2026_07_28(users, suffix):
    """ADR-0053: a 2026-07-28 client needs no handshake; its routing headers pass through the front door."""
    token = _token(users["engineer"], suffix, "analyst")[0]
    c = httpx.Client(timeout=120, headers={"Authorization": f"Bearer {token}", "MCP-Protocol-Version": "2026-07-28"})
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "e2e", "version": "0"},
    }

    def call(method: str, params: dict, name: str | None = None) -> httpx.Response:
        h = {"Mcp-Method": method} | ({"Mcp-Name": name} if name else {})
        return c.post(
            MCP, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params | {"_meta": meta}}, headers=h
        )

    found = call("server/discover", {}).json()["result"]
    assert found["supportedVersions"][0] == "2026-07-28" and found["resultType"] == "complete"
    q = call("tools/call", {"name": "run_sql", "arguments": {"sql": "SELECT 41 + 1 AS n"}}, "run_sql")
    assert q.status_code == 200, q.text
    assert q.json()["result"]["structuredContent"]["rows"] == [[42]]
    bad = call("tools/call", {"name": "run_sql", "arguments": {"sql": "SELECT 1"}}, "list_namespaces")
    assert bad.status_code == 400 and bad.json()["error"]["code"] == -32020


def test_writes_are_refused_even_for_engineers(users, admin, suffix):
    m = Mcp(_token(users["engineer"], suffix, "engineer")[0])
    m.init()
    count = f"SELECT count(*) FROM lakehouse.{GOLD_NS}.{GOLD_TABLE}"
    before = m.call("run_sql", sql=count)["structuredContent"]["rows"][0][0]
    for sql in (
        f"DELETE FROM lakehouse.{GOLD_NS}.{GOLD_TABLE}",
        f"CREATE TABLE lakehouse.{GOLD_NS}.mcp_{suffix} AS SELECT 1 AS x",
        f"INSERT INTO lakehouse.{GOLD_NS}.{GOLD_TABLE} SELECT * FROM lakehouse.{GOLD_NS}.{GOLD_TABLE} LIMIT 1",
        "COPY (SELECT 1) TO '/tmp/x.csv'",
        "ATTACH 'x.db' AS x",
    ):
        res = m.call("run_sql", sql=sql)
        assert res["isError"] is True, (sql, res)
    assert m.call("run_sql", sql=count)["structuredContent"]["rows"][0][0] == before
    audit = admin.ok("GET", "/audit", params={"limit": 500})
    rows = audit if isinstance(audit, list) else audit.get("items", [])
    assert any(r.get("action") == "mcp.sql" and r.get("outcome") == "denied" for r in rows)
    assert any(r.get("action") == "mcp.tool" and r.get("outcome") == "allowed" for r in rows)


def test_missing_or_revoked_token_is_401(users, suffix):
    r = httpx.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, timeout=30)
    assert r.status_code == 401
    assert r.headers.get("www-authenticate", "").lower().startswith("bearer")
    secret, token_id = _token(users["engineer"], suffix, "viewer")
    m = Mcp(secret)
    assert m.rpc("ping")["result"] == {}
    users["engineer"].ok("DELETE", f"/tokens/{token_id}")
    assert m.c.post(MCP, json={"jsonrpc": "2.0", "id": 9, "method": "ping"}).status_code == 401


def test_run_details_and_profile_for_explaining_runs(users, suffix):
    """M9: get_run gives an agent a run's steps, error and last log lines; profile_table gives column statistics."""
    runs = users["viewer"].ok("GET", "/pipelines/runs", params={"limit": 1})
    assert runs, "the acceptance stack has run pipelines by now"
    viewer = Mcp(_token(users["engineer"], suffix + "r", "viewer")[0])
    viewer.init()
    out = viewer.call("get_run", run_id=runs[0]["id"], log_lines=10)
    assert out["isError"] is False
    data = out["structuredContent"]
    assert data["run"]["id"] == runs[0]["id"] and "steps" in data["run"]
    assert len(data["logs"]) <= 10 and all("message" in entry for entry in data["logs"])
    assert viewer.call("profile_table", namespace="gld_markets", table="fct_daily_features")["isError"] is True

    analyst = Mcp(_token(users["engineer"], suffix + "p", "analyst")[0])
    analyst.init()
    prof = analyst.call("profile_table", namespace="gld_markets", table="fct_daily_features")["structuredContent"]
    assert prof["row_count"] > 0 and "symbol" in {c["name"] for c in prof["columns"]}


def test_oauth_sign_in_for_mcp_clients(users):
    """ADR-0051: discovery from the 401 through the TLS front door, registration, consent by a signed-in user, PKCE
    code exchange, MCP calls with the user's role, refresh rotation, and disconnecting the app."""
    import base64
    import hashlib
    import secrets
    from urllib.parse import parse_qs, urlsplit

    origin = API.removesuffix("/api")
    r = httpx.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, timeout=30)
    assert r.status_code == 401
    prm_url = r.headers["www-authenticate"].split('resource_metadata="')[1].split('"')[0]
    assert prm_url == f"{origin}/.well-known/oauth-protected-resource/api/mcp"
    prm = httpx.get(prm_url, timeout=30).json()
    assert prm["resource"] == MCP
    issuer = prm["authorization_servers"][0]
    asm = httpx.get(f"{issuer}/.well-known/oauth-authorization-server", timeout=30).json()
    assert asm["issuer"] == issuer and "S256" in asm["code_challenge_methods_supported"]

    redirect = "http://127.0.0.1:47011/callback"
    reg = httpx.post(asm["registration_endpoint"], json={"client_name": "e2e agent", "redirect_uris": [redirect]})
    assert reg.status_code == 201, reg.text
    client_id = reg.json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": "e2e-state",
        "scope": "mcp",
        "resource": MCP,
    }
    analyst = users["analyst"]
    view = analyst.ok("GET", "/oauth/authorize", params=params)["request"]
    assert view["client_name"] == "e2e agent" and view["kind"] == "registered"
    back = analyst.ok("POST", "/oauth/authorize", json={"params": params, "approve": True})["redirect"]
    q = parse_qs(urlsplit(back).query)
    assert back.startswith(redirect) and q["state"] == ["e2e-state"] and q["iss"] == [issuer]
    form = {
        "grant_type": "authorization_code",
        "code": q["code"][0],
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_verifier": verifier,
        "resource": MCP,
    }
    tok = httpx.post(asm["token_endpoint"], data=form, timeout=30)
    assert tok.status_code == 200, tok.text
    tok = tok.json()

    m = Mcp(tok["access_token"])
    m.init()
    names = {t["name"] for t in m.rpc("tools/list")["result"]["tools"]}
    assert "run_sql" in names  # analyst
    res = m.call("run_sql", sql=f"SELECT count(*) AS n FROM lakehouse.{GOLD_NS}.{GOLD_TABLE}")
    assert not res.get("isError"), res
    # The token works only for MCP.
    assert httpx.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {tok['access_token']}"}).status_code == 401

    new = httpx.post(
        asm["token_endpoint"],
        data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id},
        timeout=30,
    ).json()
    assert new["refresh_token"] != tok["refresh_token"]
    grants = analyst.ok("GET", "/oauth/grants")
    gid = next(g["id"] for g in grants if g["client_id"] == client_id)
    assert analyst.c.delete(f"/oauth/grants/{gid}").status_code == 204
    r = httpx.post(
        MCP,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"Authorization": f"Bearer {new['access_token']}"},
        timeout=30,
    )
    assert r.status_code == 401
    # A redeemed code cannot be used again (reuse would also revoke the grant it produced).
    assert httpx.post(asm["token_endpoint"], data=form, timeout=30).json()["error"] == "invalid_grant"


def test_write_tools_only_request_and_the_user_approves(users):
    """ADR-0052: an OAuth-connected agent with mcp:write requests a table description change; nothing changes until
    the engineer who connected it approves in the workspace, and then it is applied as them."""
    import base64
    import hashlib
    import secrets
    from urllib.parse import parse_qs, urlsplit

    eng = users["engineer"]
    origin = API.removesuffix("/api")
    asm = httpx.get(f"{origin}/.well-known/oauth-authorization-server", timeout=30).json()
    assert "mcp:write" in asm["scopes_supported"]
    redirect = "http://127.0.0.1:47012/callback"
    client_id = httpx.post(
        asm["registration_endpoint"], json={"client_name": "e2e writer", "redirect_uris": [redirect]}, timeout=30
    ).json()["client_id"]
    verifier = secrets.token_urlsafe(48)
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_challenge": base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode(),
        "code_challenge_method": "S256",
        "scope": "mcp mcp:write",
        "resource": MCP,
    }
    back = eng.ok("POST", "/oauth/authorize", json={"params": params, "approve": True})["redirect"]
    form = {
        "grant_type": "authorization_code",
        "code": parse_qs(urlsplit(back).query)["code"][0],
        "client_id": client_id,
        "redirect_uri": redirect,
        "code_verifier": verifier,
        "resource": MCP,
    }
    tok = httpx.post(asm["token_endpoint"], data=form, timeout=30).json()
    assert tok["scope"] == "mcp mcp:write"
    m = Mcp(tok["access_token"])
    m.init()
    assert "request_table_docs" in {t["name"] for t in m.rpc("tools/list")["result"]["tools"]}
    before = eng.ok("GET", f"/catalog/tables/{GOLD_NS}/{GOLD_TABLE}")["properties"].get("comment", "")
    note = f"Daily features (e2e {uuid.uuid4().hex[:6]})"
    req = m.call(
        "request_table_docs", namespace=GOLD_NS, table=GOLD_TABLE, comment=note, reason="documented by the e2e agent"
    )
    assert not req.get("isError"), req
    req = req["structuredContent"]
    assert req["status"] == "pending"
    assert eng.ok("GET", f"/catalog/tables/{GOLD_NS}/{GOLD_TABLE}")["properties"].get("comment") != note
    assert any(r["id"] == req["id"] for r in eng.ok("GET", "/actions", params={"status": "pending"}))
    try:
        done = eng.ok("POST", f"/actions/{req['id']}/approve")
        assert done["status"] == "approved", done
        assert eng.ok("GET", f"/catalog/tables/{GOLD_NS}/{GOLD_TABLE}")["properties"]["comment"] == note
        assert m.call("get_request", request_id=req["id"])["structuredContent"]["status"] == "approved"
    finally:
        eng.ok("PUT", f"/catalog/tables/{GOLD_NS}/{GOLD_TABLE}/docs", json={"comment": before})
    # ADR-0054: a schedule request, approved, creates the schedule as the engineer (a yearly cron, deleted after).
    pipelines = [p["name"] for p in m.call("list_pipelines")["structuredContent"]["pipelines"]]
    name = f"e2e agent schedule {uuid.uuid4().hex[:6]}"
    sreq = None
    for pl in pipelines:  # the first pipeline whose parameters all have defaults
        out = m.call("request_schedule", name=name, pipeline=pl, cron="0 3 1 1 *", reason="e2e")
        if not out.get("isError"):
            sreq = out["structuredContent"]
            break
    assert sreq is not None, pipelines
    assert not any(s["name"] == name for s in eng.ok("GET", "/schedules"))
    done = eng.ok("POST", f"/actions/{sreq['id']}/approve")
    try:
        assert done["status"] == "approved", done
        (sc,) = [s for s in eng.ok("GET", "/schedules") if s["name"] == name]
        assert sc["cron"] == "0 3 1 1 *" and sc["pipeline"] == sreq["payload"]["pipeline"]
    finally:
        if done.get("result", {}).get("schedule_id"):
            eng.ok("DELETE", f"/schedules/{done['result']['schedule_id']}")
    # ADR-0073/0074: the engine plans a requested model or edit now; approving the edit changes the model's SQL.
    project = f"e2e_agent_{uuid.uuid4().hex[:6]}"
    eng.ok("POST", "/projects", json={"name": project, "description": "e2e"})
    base = f"SELECT symbol, count(*) AS days FROM lakehouse.{GOLD_NS}.{GOLD_TABLE} GROUP BY symbol"
    model = {"project": project, "name": "days", "reason": "e2e"}
    path = f"/projects/{project}/models/days"
    bad = m.call("request_sql_model", **model, sql=base.replace("symbol", "no_such_column"))
    assert bad.get("isError") and "no_such_column" in bad["content"][0]["text"], bad
    eng.ok("POST", f"/projects/{project}/models", json={"name": "days", "sql": base})
    try:
        edit = base.replace("count(*)", "count(DISTINCT trade_date)")
        bad = m.call("request_model_edit", **model, sql=edit.replace("trade_date", "no_such_column"))
        assert bad.get("isError") and "no_such_column" in bad["content"][0]["text"], bad
        ereq = m.call("request_model_edit", **model, sql=edit)
        assert not ereq.get("isError"), ereq
        assert eng.ok("GET", path)["sql"] == base
        done = eng.ok("POST", f"/actions/{ereq['structuredContent']['id']}/approve")
        assert done["status"] == "approved", done
        assert eng.ok("GET", path)["sql"] == edit
        # ADR-0090: the same agent reads the project as files and requests several changes, saved together.
        files = m.call("get_project_files", project=project)["structuredContent"]["files"]
        assert files["models/days.sql"] == edit + "\n", files
        board = {"name": "Days", "widgets": [{"title": "Top", "chart": {"type": "table"}, "sql": "top.sql"}]}
        new = {
            "models/days.sql": base + "\n",
            "models/top.sql": "SELECT max(days) AS most FROM {{ ref('days') }}\n",
            "dashboards/days/dashboard.json": json.dumps(board),
            "dashboards/days/top.sql": f"SELECT * FROM lakehouse.mdl_{project}.top\n",
            "notebooks/look.py": "import marimo\n\napp = marimo.App()\n",
        }
        bad = {**new, "models/days.sql": base.replace("symbol", "no_such_column")}
        bad = m.call("request_project_changes", project=project, files=bad, reason="e2e")
        assert bad.get("isError") and "no_such_column" in bad["content"][0]["text"], bad
        preq = m.call("request_project_changes", project=project, files=new, reason="e2e")
        assert not preq.get("isError"), preq
        assert m.call("get_project_files", project=project)["structuredContent"]["files"] == files
        done = eng.ok("POST", f"/actions/{preq['structuredContent']['id']}/approve")
        assert done["status"] == "approved" and done["result"]["changed"] == 4, done
        after = m.call("get_project_files", project=project)["structuredContent"]["files"]
        assert {k: after[k] for k in ("models/days.sql", "models/top.sql", "notebooks/look.py")} == {
            k: new[k] for k in ("models/days.sql", "models/top.sql", "notebooks/look.py")
        }
        # ADR-0092: the agent learns which run builds the change, and it builds both models in order.
        todo = m.call("get_request", request_id=done["id"])["structuredContent"]["next"]
        assert todo["params"]["select"] == "+days +top", todo
        run = eng.ok("POST", f"/projects/{project}/models/build", json={"select": todo["params"]["select"]})
        assert eng.wait_run(run["id"])["status"] == "succeeded"
        assert eng.ok("GET", f"/catalog/tables/mdl_{project}/top")["name"] == "top"
        (made,) = [d for d in eng.ok("GET", "/dashboards") if d["project"] == project]
        eng.ok("DELETE", f"/dashboards/{made['id']}")
        eng.ok("DELETE", f"/projects/{project}/models/top")
        eng.ok("DELETE", f"/notebooks/{project}/look")
    finally:
        eng.ok("DELETE", path)
    # ADR-0060: a dashboard request runs its queries now, and approving it creates the dashboard as the engineer.
    widget = {
        "title": "Rows",
        "sql": f"SELECT count(*) AS n FROM lakehouse.{GOLD_NS}.{GOLD_TABLE}",
        "chart": "kpi",
        "y": ["n"],
    }
    board = f"e2e agent dashboard {uuid.uuid4().hex[:6]}"
    bad = m.call("request_dashboard", name=board, widgets=[{**widget, "y": ["missing"]}], reason="e2e")
    assert bad.get("isError") and "not columns" in bad["content"][0]["text"], bad
    dreq = m.call("request_dashboard", name=board, widgets=[widget], reason="e2e")
    assert not dreq.get("isError"), dreq
    assert not any(d["name"] == board for d in eng.ok("GET", "/dashboards"))
    done = eng.ok("POST", f"/actions/{dreq['structuredContent']['id']}/approve")
    assert done["status"] == "approved", done
    did = done["result"]["dashboard_id"]
    try:
        (res,) = eng.ok("POST", f"/dashboards/{did}/refresh", json={})["results"].values()
        assert res["status"] == "ok" and res["rows"][0][0] > 0, res
        # ADR-0062: the agent reads definitions, not results.
        listed = m.call("list_dashboards")["structuredContent"]["dashboards"]
        assert any(d["id"] == did and d["can_edit"] for d in listed)
        got = m.call("get_dashboard", dashboard_id=did)["structuredContent"]
        assert [w["sql"] for w in got["widgets"]] == [widget["sql"]] and "results" not in got
    finally:
        eng.ok("DELETE", f"/dashboards/{did}")
