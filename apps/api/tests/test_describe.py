"""AI-drafted table documentation (ADR-0046): metadata in, draft out, engineers save it in one Iceberg commit."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient


class Model:
    """OpenAI-compatible endpoint that replays scripted replies and records requests."""

    def __init__(self):
        self.replies: list[str] = []
        self.requests: list[dict] = []
        model = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                model.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                text = model.replies.pop(0) if model.replies else "no idea"
                data = json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def env(control_db, monkeypatch, tmp_path):
    from openlakehouse.config import get_settings
    from openlakehouse.db import LineageEdge, User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.security import hash_password, issue_token
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("gld_markets")
    data = pa.table({"symbol": ["AAA"], "close_usd": [10.5], "private_note": ["do not send"]})
    cat.create_table("gld_markets.daily_close", schema=data.schema).append(data)
    monkeypatch.setattr(catalog_routes, "principal_catalog", lambda p, env="prod", access=None: cat)

    model = Model()
    for k in ("FALLBACKS", "CLOUD_ROWS", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(f"OLH_ASSISTANT_{k}", raising=False)
    monkeypatch.setenv("OLH_ASSISTANT_URL", model.url)
    monkeypatch.setenv("OLH_ASSISTANT_MODEL", "tiny:1b")
    get_settings.cache_clear()
    tokens = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            tokens[role] = issue_token(u)[0]
        db.add(
            LineageEdge(source="slv_markets.bars", target="gld_markets.daily_close", pipeline="m", step="s", run_id="r")
        )
        db.commit()
    client = TestClient(create_app(run_startup=False))

    def call(method, path, role, **kw):
        return client.request(method, f"/api{path}", headers={"Authorization": f"Bearer {tokens[role]}"}, **kw)

    yield {"call": call, "model": model, "cat": cat}
    model.server.shutdown()
    get_settings.cache_clear()


def _audit(action):
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(e.username, e.resource, e.detail) for e in db.query(AuditEvent).filter_by(action=action)]


def test_viewer_gets_a_draft_built_from_metadata_only(env):
    env["model"].replies = [
        "<think>hm</think>```json\n"
        + json.dumps(
            {
                "table": "  Daily closing price\nper symbol. ",
                "columns": {"SYMBOL": "Ticker symbol.", "close_usd": "Closing price in US dollars.", "nope": "x"},
            }
        )
        + "\n```"
    ]
    r = env["call"]("POST", "/assistant/describe", "viewer", json={"table": "gld_markets.daily_close"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["comment"] == {"current": "", "suggested": "Daily closing price per symbol."}
    assert [(c["name"], c["suggested"]) for c in out["columns"]] == [
        ("symbol", "Ticker symbol."),
        ("close_usd", "Closing price in US dollars."),
        ("private_note", ""),
    ]
    assert out["writes"] is False and out["provider"] == "local" and out["environment"] == "prod"
    prompt = json.dumps(env["model"].requests[0]["messages"])
    assert "close_usd" in prompt and "slv_markets.bars" in prompt
    assert "do not send" not in prompt  # metadata only, never rows
    assert _audit("assistant.describe") == [
        ("viewer", "prod:gld_markets.daily_close", "columns=2/3 model=tiny:1b via=local")
    ]
    # Nothing was written.
    assert env["cat"].load_table("gld_markets.daily_close").schema().find_field("symbol").doc is None


def test_unusable_reply_and_unknown_table(env):
    env["model"].replies = ["I am not sure what this table is."]
    r = env["call"]("POST", "/assistant/describe", "viewer", json={"table": "gld_markets.daily_close"})
    assert r.status_code == 502 and "did not return descriptions" in r.json()["detail"]
    r = env["call"]("POST", "/assistant/describe", "viewer", json={"table": "gld_markets.missing"})
    assert r.status_code == 404
    r = env["call"]("POST", "/assistant/describe", "viewer", json={"table": "gld_markets.x; drop"})
    assert r.status_code == 422


def test_engineer_saves_docs_in_one_commit_and_others_cannot(env):
    body = {"comment": "Daily closes.", "columns": {"symbol": "Ticker symbol.", "close_usd": "Close in USD."}}
    assert env["call"]("PUT", "/catalog/tables/gld_markets/daily_close/docs", "analyst", json=body).status_code == 403
    before = len(env["cat"].load_table("gld_markets.daily_close").metadata.metadata_log)
    r = env["call"]("PUT", "/catalog/tables/gld_markets/daily_close/docs", "engineer", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["properties"]["comment"] == "Daily closes."
    assert {c["name"]: c["doc"] for c in out["schema"]} == {
        "symbol": "Ticker symbol.",
        "close_usd": "Close in USD.",
        "private_note": None,
    }
    tbl = env["cat"].load_table("gld_markets.daily_close")
    assert len(tbl.metadata.metadata_log) == before + 1  # one metadata commit
    assert tbl.scan().to_arrow().num_rows == 1  # data untouched
    assert ("engineer", "prod:gld_markets.daily_close", "comment=set columns=2") in _audit("catalog.docs")

    # An empty comment removes it; unchanged columns are not rewritten.
    r = env["call"](
        "PUT",
        "/catalog/tables/gld_markets/daily_close/docs",
        "engineer",
        json={"comment": "", "columns": {"symbol": "Ticker symbol."}},
    )
    assert r.status_code == 200 and "comment" not in r.json()["properties"]
    assert ("engineer", "prod:gld_markets.daily_close", "comment=set columns=0") in _audit("catalog.docs")


def test_docs_reject_unknown_columns_and_long_text(env):
    path = "/catalog/tables/gld_markets/daily_close/docs"
    r = env["call"]("PUT", path, "engineer", json={"columns": {"ghost": "x"}})
    assert r.status_code == 422 and "ghost" in r.json()["detail"]
    r = env["call"]("PUT", path, "engineer", json={"columns": {"symbol": "x" * 501}})
    assert r.status_code == 422
    r = env["call"]("PUT", "/catalog/tables/gld_markets/missing/docs", "engineer", json={"columns": {}})
    assert r.status_code == 404


def test_parse_handles_plain_json_and_cuts_long_text():
    from openlakehouse import describe

    comment, cols = describe.parse('{"description": "T", "columns": {"a": "' + "y" * 900 + '"}}', ["a", "b"])
    assert comment == "T" and len(cols["a"]) == describe.MAX_DOC and "b" not in cols
    with pytest.raises(describe.DescribeFailed):
        describe.parse('{"columns": {"zzz": "q"}}', ["a"])
