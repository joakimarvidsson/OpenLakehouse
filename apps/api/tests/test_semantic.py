"""Semantic catalog search (ADR-0049): local embeddings of table metadata, cached by text, ranked by meaning."""

from __future__ import annotations

import json
import re
import threading
import time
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


def _found(env, q: str) -> list[str]:
    r = env["client"].get("/api/catalog/semantic-search", params={"q": q}, headers=env["h"])
    assert r.status_code == 200, r.text
    return [x["table"] for x in r.json()]


def test_without_an_embedding_model_the_words_find_the_table(env, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_ASSISTANT_EMBEDDING_MODEL", "")
    get_settings.cache_clear()
    assert _found(env, "What was the amount of all orders in euros?") == ["fct_orders"]
    assert _found(env, "football teams") == []
    assert env["emb"].inputs == []


def test_when_the_embedding_model_does_not_answer_the_words_find_the_table(env, monkeypatch):
    """A cloud service without embeddings answers with an error, and a local one can be down."""
    from openlakehouse import llm

    def down(texts):
        raise llm.ModelUnavailable("local: embeddings HTTP 404")

    monkeypatch.setattr(llm, "embed", down)
    assert _found(env, "customer orders") == ["fct_orders"]


def test_a_shared_word_decides_between_tables_of_nearly_the_same_meaning(env, monkeypatch):
    from openlakehouse import semantic

    monkeypatch.setattr(semantic, "cosine", lambda q, v: 0.5)
    assert _found(env, "close by symbol")[0] == "bars"
    assert _found(env, "customer amount")[0] == "fct_orders"


def test_words_without_a_subject_do_not_count(env):
    from openlakehouse import semantic

    tables = [{"text": "slv_x.a: How many of the last year"}, {"text": "slv_x.b: Rain of cities"}]
    a, b = semantic._by_words(tables, "How many cities had rain last year?")
    assert a == 0 and b == 1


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


def test_a_table_that_moves_up_keeps_the_list_in_the_order_of_its_scores(env, monkeypatch):
    from openlakehouse import semantic

    before = semantic.search(env["cat"], "money of each client")
    assert len(before) > 1
    monkeypatch.setattr(semantic, "_finished_first", lambda tables, order, query: order[::-1])
    after = semantic.search(env["cat"], "money of each client")
    assert [h["table"] for h in after] == [h["table"] for h in before][::-1]
    assert [h["score"] for h in after] == [h["score"] for h in before]


def test_a_restart_does_not_forget_the_vectors(env):  # ADR-0218
    from openlakehouse import semantic
    from openlakehouse.db import TextVector, session_scope
    from sqlalchemy import func, select

    first = semantic.search(env["cat"], "money of each client")
    semantic._cache.clear()  # as after a restart
    env["emb"].inputs.clear()
    assert semantic.search(env["cat"], "money of each client") == first
    assert [len(x) for x in env["emb"].inputs] == [1]  # the question alone
    with session_scope() as db:  # and what a person asked is not kept
        assert db.scalar(select(func.count()).select_from(TextVector)) == 2


def test_vectors_come_back_as_they_were():
    from openlakehouse import semantic

    vector = [0.5, -0.25, 1.0]
    assert semantic._packed(vector) == b"\x00\x00\x00?\x00\x00\x80\xbe\x00\x00\x80?"
    assert semantic._floats(semantic._packed(vector)) == vector


def test_a_search_does_not_wait_for_many_new_tables(env, monkeypatch):
    """The first question after an installation waited until all 350 tables were read."""
    from openlakehouse import semantic

    semantic.search(env["cat"], "warm up")  # two tables are known
    for i in range(semantic.AT_ONCE + 2):
        env["cat"].create_table(f"slv_markets.other_{i}", schema=pa.schema([("symbol", pa.string())]))
    env["cat"].create_table("slv_markets.volcanoes", schema=pa.schema([("eruptions", pa.int64())]))
    env["emb"].inputs.clear()
    started = []
    with monkeypatch.context() as m:
        m.setattr(semantic, "learn", started.append)
        by_words = semantic.search(env["cat"], "How many eruptions were there?")
        by_meaning = semantic.search(env["cat"], "money of each client", limit=1)
    assert [len(x) for x in env["emb"].inputs] == [1, 1] and started == [env["cat"]] * 2
    assert "volcanoes" in [t["table"] for t in by_words[:2]] and by_meaning[0]["table"] == "fct_orders"
    env["emb"].inputs.clear()
    semantic.learn(env["cat"]).join(20)
    assert [len(x) for x in env["emb"].inputs] == [4, 4, 3]
    env["emb"].inputs.clear()
    assert len(semantic.search(env["cat"], "eruptions", limit=50)) == 13  # now all of them are ranked by meaning
    assert [len(x) for x in env["emb"].inputs] == [1]


def test_learning_ends_quietly_when_the_model_is_down(env, monkeypatch):
    from openlakehouse import llm, semantic

    def down(texts):
        raise llm.ModelUnavailable("down")

    monkeypatch.setattr(llm, "embed", down)
    semantic.learn(env["cat"]).join(20)
    assert semantic.learn(env["cat"]) is not None  # and it can start again
    monkeypatch.setattr(llm, "embedding_configured", lambda: False)
    assert semantic.learn(env["cat"]) is None


def test_old_vectors_are_removed(env):
    from openlakehouse import semantic
    from openlakehouse.db import TextVector, session_scope, utcnow

    with session_scope() as db:
        db.add(TextVector(key="old", vector=b"", created_at=utcnow() - semantic.KEEP * 2))
        db.add(TextVector(key="new", vector=b"", created_at=utcnow()))
        db.commit()
    semantic._forget_old()
    with session_scope() as db:
        assert db.get(TextVector, "old") is None and db.get(TextVector, "new")


def test_a_question_goes_before_the_background(monkeypatch):
    from openlakehouse import llm

    monkeypatch.setattr(llm, "QUIET_S", 2.0)
    monkeypatch.setattr(llm, "_answered_at", float("-inf"))
    done = threading.Event()

    def background():
        llm.wait_until_quiet()
        done.set()

    with llm._answer():
        threading.Thread(target=background, daemon=True).start()
        assert not done.wait(0.3)
        started = time.monotonic()
        llm.wait_until_quiet(0.1)  # but it does not wait for ever
        assert time.monotonic() - started < 5 and not done.is_set()
    assert not done.wait(0.05)  # the next step of the answer can come
    assert done.wait(20)


def test_the_finished_table_of_a_source_stands_before_its_raw_rows():
    from openlakehouse.semantic import _finished_first

    names = ["gld_currencies.fct_month", "slv_markets.ohlcv", "brz_markets.raw", "sbx_mine.x", "gld_markets.fct_day"]
    tables = [dict(zip(("namespace", "table"), n.split("."), strict=True)) for n in names]
    said = [names[i] for i in _finished_first(tables, [0, 1, 2, 3, 4], "which rates moved the most?")]
    assert said == [names[i] for i in (0, 4, 1, 3, 2)]  # the other sources keep their places
    for raw in ("raw rates", "what is in brz_markets?", "rejected rows of the rates"):
        assert _finished_first(tables, [0, 1, 2, 3, 4], raw) == [0, 1, 2, 3, 4]
