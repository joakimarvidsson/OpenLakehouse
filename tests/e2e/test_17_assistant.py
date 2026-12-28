"""Workspace assistant (ADR-0030) against the running stack and the scripted model fixture.

scripts/acceptance.sh points OLH_ASSISTANT_URL at the fixture (infra/compose/fixtures/fake_model.py). Without it
(a stack where the assistant is not configured) only the "not configured" behaviour is checked.
"""

from __future__ import annotations

import json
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
    # A viewer's agent has no SQL tool at all. Before it says no it looks at the tables, once (ADR-0222).
    viewer = users["viewer"].ok(
        "POST", "/assistant/agent", json={"messages": [{"role": "user", "content": "How many feature rows?"}]}
    )
    looked = {"tool": "find_tables", "arguments": {"query": "How many feature rows?"}, "ok": True}
    assert viewer["steps"] == [looked] and "cannot help" in viewer["answer"], viewer
    assert "run_sql" not in {t["function"]["name"] for t in _fixture_last()["tools"]}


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


@needs_model
def test_describe_drafts_from_metadata_and_engineer_saves_it(users):
    ref = "gld_markets.fct_daily_features"
    out = users["viewer"].ok("POST", "/assistant/describe", json={"table": ref})
    assert out["writes"] is False and out["comment"]["suggested"] == f"Documentation for {ref}."
    assert all(c["suggested"] == f"The {c['name']} column." for c in out["columns"]), out
    user_msg = _fixture_last()["messages"][1]["content"]
    assert "- symbol " in user_msg and "Built from:" in user_msg

    path = "/catalog/tables/gld_markets/fct_daily_features/docs"
    assert users["analyst"].put(path, json={"columns": {"symbol": "x"}}).status_code == 403
    engineer = users["engineer"]
    before = engineer.ok("GET", "/catalog/tables/gld_markets/fct_daily_features")
    old = {c["name"]: c["doc"] or "" for c in before["schema"]}
    try:
        saved = engineer.ok("PUT", path, json={"comment": "E2E docs.", "columns": {"symbol": "Ticker symbol."}})
        assert saved["properties"]["comment"] == "E2E docs."
        assert next(c for c in saved["schema"] if c["name"] == "symbol")["doc"] == "Ticker symbol."
        assert saved["current_snapshot_id"] == before["current_snapshot_id"]  # metadata only, no new snapshot
        rows = users["analyst"].ok("POST", "/sql/execute", json={"sql": f"SELECT count(*) FROM {TABLE}"})["rows"]
        assert rows[0][0] > 0
    finally:
        engineer.ok(
            "PUT",
            path,
            json={"comment": before["properties"].get("comment", ""), "columns": {"symbol": old["symbol"]}},
        )


@needs_model
def test_agent_stream_shows_steps_and_saves_the_conversation(users):
    """ADR-0047: the streamed turn reports the tool step before the answer, and the turn is saved for its owner."""
    analyst = users["analyst"]
    body = {"messages": [{"role": "user", "content": "How many feature rows?"}]}
    with analyst.c.stream("POST", "/assistant/agent/stream", json=body) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        events = []
        for line in r.iter_lines():
            if line.startswith("event: "):
                events.append([line[7:]])
            elif line.startswith("data: "):
                events[-1].append(json.loads(line[6:]))
    assert [e[0] for e in events] == ["step", "turn"], events
    assert events[0][1]["tool"] == "run_sql" and events[0][1]["ok"] is True
    turn = events[1][1]
    cid = turn["conversation_id"]
    saved = analyst.ok("GET", f"/assistant/conversations/{cid}")
    assert [m["role"] for m in saved["messages"]] == ["user", "assistant"]
    assert saved["messages"][1]["content"] == turn["answer"] and saved["messages"][1]["steps"] == turn["steps"]
    assert cid in [c["id"] for c in analyst.ok("GET", "/assistant/conversations")]
    assert users["viewer"].get(f"/assistant/conversations/{cid}").status_code == 404
    analyst.ok("DELETE", f"/assistant/conversations/{cid}")


def test_a_question_can_be_scheduled(users):
    """ADR-0069: stored with its next time, private to its owner, and at most hourly."""
    analyst = users["analyst"]
    body = {"question": "Are any checks failing?", "cron": "0 7 * * *", "timezone": "Europe/Stockholm"}
    task = analyst.ok("POST", "/assistant/tasks", json=body)
    assert task["enabled"] and task["next_run_at"] and task["conversation_id"] is None
    assert task["id"] in [t["id"] for t in analyst.ok("GET", "/assistant/tasks")]
    assert task["id"] not in [t["id"] for t in users["viewer"].ok("GET", "/assistant/tasks")]
    assert analyst.post("/assistant/tasks", json={**body, "cron": "*/5 * * * *"}).status_code == 422
    assert users["viewer"].c.delete(f"/assistant/tasks/{task['id']}").status_code == 404
    analyst.ok("DELETE", f"/assistant/tasks/{task['id']}")


@needs_model
def test_model_tests_are_drafted_from_metadata_and_validated(users):
    """ADR-0048: suggestions for a SQL model are validated like saved tests; nothing is written."""
    sql = f"SELECT symbol, count(*) AS days FROM {TABLE} GROUP BY symbol"
    assert users["viewer"].post("/assistant/model-tests", json={"sql": sql}).status_code == 403
    out = users["analyst"].ok("POST", "/assistant/model-tests", json={"sql": sql, "description": "Days per symbol"})
    assert out["tests"] == [{"type": "not_null", "column": "symbol"}, {"type": "min_rows", "min_rows": 1}]
    assert [r["test"] for r in out["rejected"]] == [{"type": "bogus"}] and out["writes"] is False
    user_msg = _fixture_last()["messages"][1]["content"]
    assert "Output columns: symbol, days" in user_msg and f"{TABLE}(symbol" in user_msg


@needs_model
def test_metrics_are_drafted_from_metadata_and_checked(users):
    """ADR-0096: drafts are checked by the engine against the real table; nothing is saved until a person does."""
    ref = {"table": TABLE.removeprefix("lakehouse.")}
    assert users["analyst"].post("/assistant/metrics", json=ref).status_code == 403
    out = users["engineer"].ok("POST", "/assistant/metrics", json=ref)
    assert [m["name"] for m in out["metrics"]] == ["e2e_drafted_rows"] and out["writes"] is False
    assert [r["name"] for r in out["rejected"]] == ["e2e_drafted_wrong"], out
    assert "- symbol string" in _fixture_last()["messages"][1]["content"]
    assert "e2e_drafted_rows" not in [m["name"] for m in users["viewer"].ok("GET", "/metric-definitions")]


@needs_model
def test_semantic_search_finds_tables_by_meaning(users):
    """ADR-0049: tables ranked by a (stand-in) embedding of their metadata; viewers can use it, also over MCP."""
    hits = users["viewer"].ok("GET", "/catalog/semantic-search", params={"q": "daily closing prices per symbol"})
    assert hits and all({"namespace", "table", "score"} <= set(h) for h in hits)
    assert "gld_markets.fct_daily_features" in [f"{h['namespace']}.{h['table']}" for h in hits[:5]], hits
    assert hits == sorted(hits, key=lambda h: -h["score"])


@needs_model
def test_a_checked_query_is_used_for_its_question(users):
    """ADR-0113: an engineer confirms a query on the live catalog, and an analyst's answer says that it used it."""
    sql = f"SELECT count(*) AS n FROM {TABLE}"
    question = "How many feature rows are there?"
    saved = users["analyst"].ok("POST", "/sql/saved", json={"name": "Feature rows", "sql": sql})
    url = f"/sql/saved/{saved['id']}"
    try:
        assert users["analyst"].put(f"{url}/question", json={"question": question}).status_code == 403
        assert users["engineer"].ok("PUT", f"{url}/question", json={"question": question})["checked_by"]
        body = {"messages": [{"role": "user", "content": "how many feature rows"}], "save": False}
        out = users["analyst"].ok("POST", "/assistant/agent", json=body)
        assert [c["question"] for c in out["checked"]] == [question], out
        assert "An engineer checked these queries" in _fixture_last()["messages"][0]["content"]
    finally:
        users["analyst"].ok("DELETE", url)
