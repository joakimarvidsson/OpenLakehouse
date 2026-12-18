"""Semantic catalog search (ADR-0049): local embeddings of table metadata, cached by text, ranked by meaning."""

from __future__ import annotations

import json
import re
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

SYNONYMS = {"revenue": "amount", "spend": "amount", "money": "amount", "client": "customer", "customers": "customer"}


def bag(text: str) -> list[float]:
    """A deterministic stand-in for an embedding: hashed bag of words with a few synonyms folded together."""
    v = [0.0] * 64
    for w in re.findall(r"[a-z]+", text.lower()):
        v[zlib.crc32(SYNONYMS.get(w, w).encode()) % 64] += 1.0
    return v


class Embedder:
    def __init__(self):
        self.inputs: list[list[str]] = []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                assert self.path.endswith("/embeddings") and body["model"] == "embed:tiny"
                me.inputs.append(body["input"])
                data = {"data": [{"index": i, "embedding": bag(t)} for i, t in enumerate(body["input"])]}
                raw = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def env(control_db, monkeypatch, tmp_path):
    from openlakehouse import semantic
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.security import hash_password, issue_token
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("gld_sales")
    cat.create_namespace("slv_markets")
    orders = cat.create_table(
        "gld_sales.fct_orders", schema=pa.schema([("customer", pa.string()), ("amount", pa.float64())])
    )
    with orders.update_schema() as us:
        us.update_column("amount", doc="Order amount in euros")
    orders.transaction().set_properties(comment="One row per customer order").commit_transaction()
    cat.create_table("slv_markets.bars", schema=pa.schema([("symbol", pa.string()), ("close", pa.float64())]))
    monkeypatch.setattr(catalog_routes, "principal_catalog", lambda p, env="prod", access=None: cat)
    semantic._cache.clear()

    emb = Embedder()
    monkeypatch.setenv("OLH_ASSISTANT_URL", emb.url)
    monkeypatch.setenv("OLH_ASSISTANT_EMBEDDING_MODEL", "embed:tiny")
    get_settings.cache_clear()
    with session_scope() as db:
        u = User(username="viewer", display_name="v", role="viewer", password_hash=hash_password("x" * 12))
        db.add(u)
        db.flush()
        token = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))
    h = {"Authorization": f"Bearer {token}"}
    yield {"client": client, "h": h, "emb": emb, "cat": cat}
    emb.server.shutdown()
    get_settings.cache_clear()


def test_ranks_tables_by_meaning_and_embeds_each_table_once(env):
    c, h = env["client"], env["h"]
    r = c.get("/api/catalog/semantic-search", params={"q": "how much money each client spent"}, headers=h)
    assert r.status_code == 200, r.text
    hits = r.json()
    assert [(x["namespace"], x["table"]) for x in hits] == [("gld_sales", "fct_orders"), ("slv_markets", "bars")]
    assert hits[0]["comment"] == "One row per customer order" and hits[0]["score"] > hits[1]["score"]
    texts = env["emb"].inputs[0]
    assert any("amount: Order amount in euros" in t for t in texts)
    # Second search: tables are cached, only the query is embedded.
    c.get("/api/catalog/semantic-search", params={"q": "stock closing prices"}, headers=h)
    assert len(env["emb"].inputs[2]) == 1 and env["emb"].inputs[2][0].endswith("Query: stock closing prices")
    # Changed metadata is embedded again.
    with env["cat"].load_table("slv_markets.bars").update_schema() as us:
        us.update_column("close", doc="Closing price")
    c.get("/api/catalog/semantic-search", params={"q": "prices"}, headers=h)
    assert len(env["emb"].inputs[3]) == 1 and "close: Closing price" in env["emb"].inputs[3][0]


def test_without_an_embedding_model_search_says_why(env, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_ASSISTANT_EMBEDDING_MODEL", "")
    get_settings.cache_clear()
    r = env["client"].get("/api/catalog/semantic-search", params={"q": "orders"}, headers=env["h"])
    assert r.status_code == 503 and "local model" in r.json()["detail"]


def test_mcp_find_tables(env):
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "find_tables", "arguments": {"query": "customer spend"}},
    }
    r = env["client"].post("/api/mcp", json=body, headers={**env["h"], "Accept": "application/json, text/event-stream"})
    res = r.json()["result"]
    assert res["isError"] is False and res["structuredContent"]["tables"][0]["table"] == "fct_orders"
