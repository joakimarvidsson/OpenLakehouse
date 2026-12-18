"""Workspace assistant (ADR-0030) against the running stack and the scripted model fixture.

scripts/acceptance.sh points OLH_ASSISTANT_URL at the fixture (infra/compose/fixtures/fake_model.py). Without it
(a stack where the assistant is not configured) only the "not configured" behaviour is checked.
"""

from __future__ import annotations

import os

import httpx
import pytest

TABLE = "lakehouse.gld_markets.fct_daily_features"
CONFIGURED = bool(os.environ.get("OLH_ASSISTANT_URL"))
needs_model = pytest.mark.skipif(not CONFIGURED, reason="OLH_ASSISTANT_URL is not set for this stack")


def _fixture_last() -> dict:
    return httpx.get("http://olh-fake-model:8000/last", timeout=10).json()


def test_status_and_roles(users):
    st = users["viewer"].ok("GET", "/assistant/status")
    assert st["configured"] is CONFIGURED and st["executes_sql"] is False
    assert users["viewer"].post("/assistant/sql", json={"question": "count rows per symbol"}).status_code == 403
    if not CONFIGURED:
        assert users["analyst"].post("/assistant/sql", json={"question": "count rows per symbol"}).status_code == 503


@needs_model
def test_suggestion_from_live_catalog_runs_with_the_users_role(users):
    analyst = users["analyst"]
    out = analyst.ok("POST", "/assistant/sql", json={"question": "count rows per symbol"})
    assert out["valid"] is True and out["error"] is None, out
    assert TABLE in out["tables"] and TABLE in out["sql"]
    # The assistant only suggested; running it is an ordinary query with the analyst's own role.
    got = analyst.ok("POST", "/sql/execute", json={"sql": out["sql"]})
    want = analyst.ok(
        "POST", "/sql/execute", json={"sql": f"SELECT symbol, count(*) FROM {TABLE} GROUP BY symbol ORDER BY symbol"}
    )
    assert got["rows"] == want["rows"] and got["row_count"] > 0
    # The model received the table's schema but none of its rows.
    sent = _fixture_last()
    system = sent["messages"][0]["content"]
    assert f"{TABLE}(symbol" in system
    sample = analyst.ok("POST", "/sql/execute", json={"sql": f"SELECT close FROM {TABLE} LIMIT 1"})["rows"][0][0]
    assert repr(sample) not in system and str(sample) not in system
    assert sent["temperature"] == 0 and sent["model"] == os.environ.get("OLH_ASSISTANT_MODEL", sent["model"])


@needs_model
def test_destructive_suggestion_is_refused_and_nothing_runs(users):
    out = users["engineer"].ok("POST", "/assistant/sql", json={"question": "drop the features table"})
    assert out["valid"] is False and out["attempts"] == 2
    assert "SELECT" in out["error"]
    # Still there: the assistant never executes, even for an engineer who could.
    users["analyst"].ok("POST", "/sql/execute", json={"sql": f"SELECT count(*) FROM {TABLE}"})


@needs_model
def test_explain(users):
    sql = f"SELECT symbol, count(*) FROM {TABLE} GROUP BY symbol"
    out = users["analyst"].ok("POST", "/assistant/explain", json={"sql": sql})
    assert out["explanation"] == "Counts the rows for each symbol."
    assert f"{TABLE}(symbol" in _fixture_last()["messages"][0]["content"]


@needs_model
def test_agent_answers_with_the_users_read_only_tools(users):
    """Workspace agent (ADR-0045): the tool call runs on the live lakehouse as the analyst; the answer quotes it."""
    analyst = users["analyst"]
    want = analyst.ok("POST", "/sql/execute", json={"sql": f"SELECT count(*) FROM {TABLE}"})["rows"][0][0]
    out = analyst.ok(
        "POST", "/assistant/agent", json={"messages": [{"role": "user", "content": "How many feature rows?"}]}
    )
    assert out["answer"] == f"{TABLE} has {want} rows.", out
    assert out["steps"] == [{"tool": "run_sql", "arguments": {"sql": f"SELECT count(*) AS n FROM {TABLE}"}, "ok": True}]
    assert out["executes"] is False and out["proposals"] == []
    # A viewer's agent has no SQL tool at all.
    viewer = users["viewer"].ok(
        "POST", "/assistant/agent", json={"messages": [{"role": "user", "content": "How many feature rows?"}]}
    )
    assert viewer["steps"] == [] and "cannot help" in viewer["answer"]


@needs_model
def test_agent_only_proposes_a_pipeline_run(users):
    engineer = users["engineer"]
    before = len(engineer.ok("GET", "/pipelines/runs", params={"pipeline": "markets_medallion", "limit": 100}))
    out = engineer.ok("POST", "/assistant/agent", json={"messages": [{"role": "user", "content": "Refresh markets"}]})
    assert out["proposals"] == [
        {
            "kind": "pipeline_run",
            "pipeline": "markets_medallion",
            "params": {},
            "reason": "You asked to refresh markets.",
        }
    ]
    after = len(engineer.ok("GET", "/pipelines/runs", params={"pipeline": "markets_medallion", "limit": 100}))
    assert after == before  # nothing started until the user approves it in the UI
