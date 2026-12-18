"""MCP server (M7, ADR-0025) against the running stack, through the TLS front door.

* A service-account API token (the way an assistant is meant to connect) completes the MCP handshake and lists
  only the tools its role allows.
* An analyst token queries Gold with run_sql and reads table metadata and lineage.
* Writes are refused for every role, including an engineer token, and the table is unchanged afterwards.
* Calls are audited; a missing or revoked token gets 401.
* Catalog metadata is readable as olh:// resources, and the prompts are filtered by role.
"""

from __future__ import annotations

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

    def call(self, name: str, **args) -> dict:
        return self.rpc("tools/call", {"name": name, "arguments": args})["result"]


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
