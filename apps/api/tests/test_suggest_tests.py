"""AI-drafted data tests for SQL models (ADR-0048): metadata in, validated suggestions out, nothing saved."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient
from test_describe import Model

SQL = (
    "SELECT symbol, count(*) AS days, avg(close) AS avg_close\n"
    "FROM lakehouse.slv_markets.bars JOIN {{ ref('symbols') }} USING (symbol) GROUP BY symbol"
)


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse import assistant
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    monkeypatch.setattr(assistant, "list_all_tables", lambda: [("slv_markets", "bars"), ("gld_x", "other")])
    monkeypatch.setattr(assistant, "load_columns", lambda ns, t: [("symbol", "string"), ("close", "double")])
    model = Model()
    for k in ("FALLBACKS", "CLOUD_ROWS", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(f"OLH_ASSISTANT_{k}", raising=False)
    monkeypatch.setenv("OLH_ASSISTANT_URL", model.url)
    monkeypatch.setenv("OLH_ASSISTANT_MODEL", "tiny:1b")
    get_settings.cache_clear()
    tokens = {}
    with session_scope() as db:
        for role in ("viewer", "analyst"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            tokens[role] = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))

    def post(role, body):
        return client.post("/api/assistant/model-tests", json=body, headers={"Authorization": f"Bearer {tokens[role]}"})

    yield {"post": post, "model": model}
    model.server.shutdown()
    get_settings.cache_clear()


def test_suggestions_are_validated_deduplicated_and_built_from_metadata(env):
    env["model"].replies = [
        json.dumps(
            {
                "tests": [
                    {"type": "unique", "column": "symbol"},
                    {"type": "not_null", "column": "symbol"},
                    {"type": "min_rows", "min_rows": 1},
                    {"type": "expression", "expression": "avg_close >= 0", "warn_only": True},
                    {"type": "not_null", "column": "ghost"},
                    {"type": "expression", "expression": "1; DROP TABLE x"},
                    {"type": "bogus"},
                    {"type": "unique", "column": "symbol"},
                ]
            }
        )
    ]
    r = env["post"](
        "analyst", {"sql": SQL, "description": "Per symbol", "tests": [{"type": "not_null", "column": "symbol"}]}
    )
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["tests"] == [
        {"type": "unique", "column": "symbol"},
        {"type": "min_rows", "min_rows": 1},
        {"type": "expression", "expression": "avg_close >= 0", "warn_only": True},
    ]
    assert [x["test"].get("column") or x["test"]["type"] for x in out["rejected"]] == ["ghost", "expression", "bogus"]
    assert "not an output column" in out["rejected"][0]["reason"]
    assert out["output_columns"] == ["symbol", "days", "avg_close"] and out["writes"] is False
    prompt = json.dumps(env["model"].requests[0]["messages"])
    assert "lakehouse.slv_markets.bars(symbol string, close double)" in prompt
    assert "gld_x" not in prompt and "Per symbol" in prompt


def test_roles_star_queries_and_unusable_replies(env):
    assert env["post"]("viewer", {"sql": SQL}).status_code == 403
    env["model"].replies = ['[{"type": "not_null", "column": "anything"}]']
    out = env["post"]("analyst", {"sql": "SELECT * FROM lakehouse.slv_markets.bars"}).json()
    assert out["output_columns"] is None and out["tests"] == [{"type": "not_null", "column": "anything"}]
    env["model"].replies = ["Looks fine to me."]
    r = env["post"]("analyst", {"sql": SQL})
    assert r.status_code == 502 and "did not return a list of tests" in r.json()["detail"]
