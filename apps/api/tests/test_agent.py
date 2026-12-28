"""Workspace agent (ADR-0045): tool loop as the caller, role-filtered tools, proposals only, rows stay local."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from openlakehouse.lakehouse.query import QueryResult


class ScriptedModel:
    """OpenAI-compatible endpoint that replays scripted messages (text or tool calls) and records requests."""

    def __init__(self):
        self.script: list[dict] = []
        self.requests: list[dict] = []
        self.status = 200
        model = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path.endswith("/embeddings"):  # a chat model only
                    return self.send_error(404)
                model.requests.append(body)
                msg = model.script.pop(0) if model.script else {"content": "done"}
                msg = {"role": "assistant", **msg}
                choice = {"finish_reason": msg.pop("finish_reason", "stop"), "message": msg}
                data = json.dumps({"choices": [choice]}).encode()
                self.send_response(model.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


def call(name, args, id_="c1"):
    return {"tool_calls": [{"id": id_, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.pipelines.base import Param, Pipeline
    from openlakehouse.pipelines.runner import runner
    from openlakehouse.routers import catalog as catalog_routes
    from openlakehouse.routers import mcp
    from openlakehouse.routers import pipelines as pipeline_routes
    from openlakehouse.security import hash_password, issue_token

    local = ScriptedModel()
    for k in ("FALLBACKS", "CLOUD_ROWS", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(f"OLH_ASSISTANT_{k}", raising=False)
    monkeypatch.setenv("OLH_ASSISTANT_URL", local.url)
    monkeypatch.setenv("OLH_ASSISTANT_MODEL", "tiny:1b")
    get_settings.cache_clear()
    sessions = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            sessions[role] = issue_token(u)[0]
        db.commit()

    sql_seen = []

    class FakeQueries:
        def execute(self, sql, access, limit, query_id=None, timeout_s=None, params=None, principal=None):
            from openlakehouse.lakehouse.query import check_allowed

            stype = check_allowed(sql, access)  # the real service's guard: raises SqlRejected for writes
            sql_seen.append((sql, access, principal.username))
            return QueryResult(
                query_id=query_id or "q",
                columns=[{"name": "n", "type": "BIGINT"}],
                rows=[[42]],
                row_count=1,
                truncated=False,
                elapsed_ms=3,
                statement_type=stype,
            )

    monkeypatch.setattr(
        catalog_routes, "list_tables", lambda ns, p, env: [{"namespace": ns, "name": "fct_orders", "layer": "gold"}]
    )
    monkeypatch.setattr(pipeline_routes, "list_pipelines", lambda p, db: [{"name": "markets_medallion"}])
    markets = Pipeline("markets_medallion", "Markets", "", "markets", [], [Param("days", "integer", 1)])
    monkeypatch.setattr(runner(), "pipelines", {"markets_medallion": markets})
    monkeypatch.setattr(mcp, "query_service", lambda: FakeQueries())
    client = TestClient(create_app(run_startup=False))

    def turn(role, *texts):
        msgs = [{"role": "user" if i % 2 == 0 else "assistant", "content": t} for i, t in enumerate(texts)]
        return client.post(
            "/api/assistant/agent", json={"messages": msgs}, headers={"Authorization": f"Bearer {sessions[role]}"}
        )

    def req(method, path, role, **kw):
        return client.request(method, f"/api{path}", headers={"Authorization": f"Bearer {sessions[role]}"}, **kw)

    yield {"turn": turn, "local": local, "sql": sql_seen, "req": req, "client": client}
    local.server.shutdown()
    get_settings.cache_clear()


def _audit(action):
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(e.username, e.outcome, e.resource) for e in db.query(AuditEvent).filter_by(action=action)]


def test_tool_loop_answers_with_the_users_tools_and_is_audited(env):
    env["local"].script = [
        call("list_tables", {"namespace": "gld_sales"}),
        call("run_sql", {"sql": "SELECT count(*) AS n FROM lakehouse.gld_sales.fct_orders"}, "c2"),
        {"content": "<think>count</think>There are 42 orders in gld_sales.fct_orders."},
    ]
    r = env["turn"]("analyst", "How many orders are there?")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["answer"] == "There are 42 orders in gld_sales.fct_orders."
    assert [(s["tool"], s["ok"]) for s in out["steps"]] == [("list_tables", True), ("run_sql", True)]
    assert out["executes"] is False and out["provider"] == "local" and out["model"] == "tiny:1b"
    # The SQL ran on the read-only catalog as the user, not as a service account.
    assert env["sql"] == [("SELECT count(*) AS n FROM lakehouse.gld_sales.fct_orders", "read", "analyst")]
    first, last = env["local"].requests[0], env["local"].requests[-1]
    names = {t["function"]["name"] for t in first["tools"]}
    assert {"list_tables", "run_sql", "propose_query"} <= names and "propose_pipeline_run" not in names
    assert "analyst" in first["messages"][0]["content"]
    tool_msgs = [m for m in last["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"] and '"rows": [[42]]' in tool_msgs[1]["content"]
    assert ("analyst", "allowed", "How many orders are there?") in _audit("assistant.agent")
    assert {a[2] for a in _audit("mcp.tool")} >= {"list_tables", "run_sql"}


def test_viewer_gets_no_sql_and_a_forbidden_tool_call_is_refused(env):
    env["local"].script = [call("run_sql", {"sql": "SELECT 1"}), {"content": "I cannot query data."}]
    out = env["turn"]("viewer", "Show me rows").json()
    names = {t["function"]["name"] for t in env["local"].requests[0]["tools"]}
    assert "run_sql" not in names and "preview_table" not in names and "list_tables" in names
    assert out["steps"] == [{"tool": "run_sql", "arguments": {"sql": "SELECT 1"}, "ok": False}]
    assert env["sql"] == []


def test_writes_are_refused_and_changes_are_only_proposed(env):
    env["local"].script = [
        call("run_sql", {"sql": "DROP TABLE lakehouse.gld_sales.fct_orders"}),
        call("propose_pipeline_run", {"pipeline": "nope", "reason": "x"}, "c2"),
        call("propose_pipeline_run", {"pipeline": "markets_medallion", "params": {"days": 5}, "reason": "stale"}, "c3"),
        call("propose_query", {"title": "Orders", "sql": "SELECT * FROM lakehouse.gld_sales.fct_orders"}, "c4"),
        {"content": "I proposed a run and a query."},
    ]
    out = env["turn"]("engineer", "Refresh markets and drop orders").json()
    assert [s["ok"] for s in out["steps"]] == [False, False, True, True]
    assert out["proposals"] == [
        {"kind": "pipeline_run", "pipeline": "markets_medallion", "params": {"days": 5}, "reason": "stale"},
        {"kind": "query", "title": "Orders", "sql": "SELECT * FROM lakehouse.gld_sales.fct_orders"},
    ]
    tool_texts = [m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"]
    assert "rejected" in tool_texts[0].lower() and "unknown pipeline" in tool_texts[1]
    # The DROP never reached the engine; the proposed query was planned, then run for one row.
    assert [s for s, *_ in env["sql"]] == [
        "EXPLAIN SELECT * FROM lakehouse.gld_sales.fct_orders",
        "SELECT * FROM lakehouse.gld_sales.fct_orders",
    ]


def test_a_run_that_could_not_start_is_not_proposed(env):
    wrong = {"pipeline": "markets_medallion", "params": {"weeks": 1}, "reason": "stale"}
    env["local"].script = [call("propose_pipeline_run", wrong), {"content": "I could not."}]
    out = env["turn"]("engineer", "Refresh markets").json()
    assert out["proposals"] == [] and out["steps"][0]["ok"] is False
    told = [m["content"] for m in env["local"].requests[1]["messages"] if m["role"] == "tool"]
    assert "Unknown parameters: ['weeks']" in told[0] and "list_pipelines" in told[0]


def test_a_model_that_replies_with_nothing_is_asked_to_go_on(env):
    from openlakehouse.agent import ANSWER_NOW, NUDGE

    env["local"].script = [
        call("list_tables", {"namespace": "gld_sales"}),
        {"content": "<think>hm</think>"},
        {"content": "There is one table."},
    ]
    out = env["turn"]("viewer", "Which tables are there?").json()
    assert out["answer"] == "There is one table."
    assert env["local"].requests[-1]["messages"][-1] == {"role": "user", "content": NUDGE}
    # The second time it is told to answer. The tools stay: they are the start of the prompt (ADR-0227).
    env["local"].requests.clear()
    env["local"].script = [{"content": ""}, {"content": ""}, {"content": "There is one table."}]
    out = env["turn"]("viewer", "Which tables are there?").json()
    first, second, third = env["local"].requests
    assert out["answer"] == "There is one table." and first["tools"] == second["tools"] == third["tools"]
    assert third["messages"][-1] == {"role": "user", "content": ANSWER_NOW}
    env["local"].requests.clear()
    env["local"].script = [{"content": ""}, {"content": ""}, {"content": ""}, {"content": "too late"}]
    out = env["turn"]("viewer", "hi").json()
    assert "could not find an answer" in out["answer"] and len(env["local"].requests) == 3


def test_an_answer_cut_off_by_a_full_context_says_so(env):
    from openlakehouse.agent import CUT_OFF

    env["local"].script = [{"content": "I found 99 tab", "finish_reason": "length"}, {"content": "never asked"}]
    out = env["turn"]("viewer", "Which tables are there?").json()
    assert out["answer"] == f"I found 99 tab\n\n{CUT_OFF}"
    cut = {**call("list_tables", {"namespace": "gld_sales"}), "finish_reason": "length"}
    env["local"].script = [cut, {"content": "never asked"}]
    out = env["turn"]("viewer", "Which tables are there?").json()
    assert out["answer"] == CUT_OFF and out["steps"] == []


def test_a_repeated_failing_call_is_pointed_out(env):
    bad = call("propose_query", {"title": "t", "sql": "SELEC 1"})
    env["local"].script = [bad, bad, {"content": "I give up."}]
    env["turn"]("viewer", "write a query")
    first, second = [m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"]
    assert "exactly this call before" in second and "exactly this call before" not in first


def test_a_proposed_query_must_be_a_query_that_the_engine_accepts(env):
    ok = "SELECT 1 AS n"
    bad = ["", "SELEC 1", "SELECT 1; SELECT 2", "DELETE FROM lakehouse.gld_sales.fct_orders"]
    env["local"].script = [call("propose_query", {"title": "t", "sql": q}) for q in (*bad, ok)] + [{"content": "ok"}]
    out = env["turn"]("viewer", "write a query").json()
    assert [s["ok"] for s in out["steps"]] == [False] * len(bad) + [True]
    assert out["proposals"] == [{"kind": "query", "title": "t", "sql": ok}]
    assert env["sql"] == []  # viewers may not run SQL, so theirs is only parsed


def test_rows_never_go_to_a_cloud_fallback_unless_allowed(env, monkeypatch):
    from openlakehouse import llm
    from openlakehouse.config import get_settings

    cloud = ScriptedModel()
    monkeypatch.setitem(llm.CLOUD_PRESETS, "openrouter", llm.Preset("openrouter", cloud.url, "m:free", "x", "x"))
    monkeypatch.setenv("OLH_ASSISTANT_FALLBACKS", "openrouter")
    monkeypatch.setenv("OLH_ASSISTANT_OPENROUTER_API_KEY", "k")  # pragma: allowlist secret
    get_settings.cache_clear()
    env["local"].status = 503  # local model down: the cloud fallback answers the first step
    cloud.script = [call("run_sql", {"sql": "SELECT 1 AS n"})]
    r = env["turn"]("analyst", "count")
    assert r.status_code == 502 and "only sent to a local model" in r.json()["detail"]
    assert "local: HTTP 503" in r.json()["detail"]
    assert len(cloud.requests) == 1  # the follow-up holding the rows was not sent to the cloud

    # Column statistics hold table values too (min, max): the same rule applies.
    from openlakehouse.routers import catalog as catalog_routes

    monkeypatch.setattr(catalog_routes, "profile", lambda ns, t, p, e: {"row_count": 1, "columns": [{"min": "ann"}]})
    cloud.script = [call("profile_table", {"namespace": "gld_sales", "table": "fct_orders"})]
    r = env["turn"]("analyst", "profile")
    assert r.status_code == 502 and "only sent to a local model" in r.json()["detail"]
    assert len(cloud.requests) == 2

    monkeypatch.setenv("OLH_ASSISTANT_CLOUD_ROWS", "true")
    get_settings.cache_clear()
    cloud.script = [call("run_sql", {"sql": "SELECT 1 AS n"}), {"content": "42"}]
    out = env["turn"]("analyst", "count").json()
    assert out["answer"] == "42" and out["provider"] == "openrouter"
    cloud.server.shutdown()


def test_earlier_answers_that_rest_on_rows_stay_local(env, monkeypatch):
    """ADR-0255: the answer "ann has 14.5" in the conversation is as private as the rows it came from."""
    from openlakehouse import llm
    from openlakehouse.config import get_settings

    cloud = ScriptedModel()
    monkeypatch.setitem(llm.CLOUD_PRESETS, "openrouter", llm.Preset("openrouter", cloud.url, "m:free", "x", "x"))
    monkeypatch.setenv("OLH_ASSISTANT_FALLBACKS", "openrouter")
    monkeypatch.setenv("OLH_ASSISTANT_OPENROUTER_API_KEY", "k")  # pragma: allowlist secret
    get_settings.cache_clear()

    said: list[dict[str, str]] = []
    conversation = None

    def ask(question):
        nonlocal conversation
        said.append({"role": "user", "content": question})
        r = env["req"]("POST", "/assistant/agent", "analyst", json={"messages": said, "conversation_id": conversation})
        if r.status_code == 200:
            conversation = r.json()["conversation_id"]
            said.append({"role": "assistant", "content": r.json()["answer"]})
        return r

    # Nothing was read from a table: the cloud may go on with the conversation
    env["local"].status = 503
    cloud.script = [{"content": "It holds orders."}, {"content": "Yes, orders."}]
    assert ask("What does this lakehouse hold?").status_code == 200
    assert ask("Orders?").json()["provider"] == "openrouter"
    # The local model reads rows, and then answers once without reading them again
    env["local"].status = 200
    env["local"].script = [
        call("run_sql", {"sql": "SELECT 1 AS n"}),
        {"content": "There are 42."},
        {"content": "Yes, 42."},
    ]
    assert ask("How many orders?").json()["answer"] == "There are 42."
    assert ask("Sure?").json()["answer"] == "Yes, 42."
    env["local"].status = 503
    r = ask("And the year before?")
    assert r.status_code == 502 and "only sent to a local model" in r.json()["detail"]
    assert len(cloud.requests) == 2
    # An answer that we have not saved can come from anywhere
    r = env["turn"]("analyst", "How many?", "42", "Sure?")
    assert r.status_code == 502 and len(cloud.requests) == 2
    monkeypatch.setenv("OLH_ASSISTANT_CLOUD_ROWS", "true")
    get_settings.cache_clear()
    cloud.script = [{"content": "Yes."}]
    assert env["turn"]("analyst", "How many?", "42", "Sure?").status_code == 200
    cloud.server.shutdown()


def test_steps_are_bounded_and_history_is_validated(env, monkeypatch):
    from openlakehouse.agent import ANSWER_NOW
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_ASSISTANT_AGENT_MAX_STEPS", "2")
    get_settings.cache_clear()
    env["local"].script = [call("list_pipelines", {}), call("list_pipelines", {}, "c2"), {"content": "stopped"}]
    out = env["turn"]("viewer", "loop forever").json()
    assert len(out["steps"]) == 2 and out["answer"] == "stopped"
    first, *_, final = env["local"].requests
    assert final["tools"] == first["tools"] and final["messages"][-1]["content"] == ANSWER_NOW  # it must answer
    # A call at the last step is not run. The model is asked once more, now without tools.
    env["local"].requests.clear()
    env["local"].script = [*[call("list_pipelines", {}, f"c{i}") for i in range(3)], {"content": "stopped"}]
    out = env["turn"]("viewer", "loop forever").json()
    assert len(out["steps"]) == 2 and out["answer"] == "stopped"
    assert [bool(r.get("tools")) for r in env["local"].requests] == [True, True, True, False]
    assert env["turn"]("viewer", "q", "a").status_code == 422  # last message must be the user's


def _events(text):
    """Parse a server-sent-events body into (event, data) pairs."""
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(line.split(": ", 1) for line in block.splitlines())
        out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_turns_are_saved_per_owner_and_can_be_continued_and_deleted(env):
    req = env["req"]
    env["local"].script = [{"content": "Hello analyst."}, {"content": "Still here."}]
    first = req("POST", "/assistant/agent", "analyst", json={"messages": [{"role": "user", "content": "Hi  there"}]})
    assert first.status_code == 200, first.text
    cid = first.json()["conversation_id"]
    assert cid
    history = [
        {"role": "user", "content": "Hi  there"},
        {"role": "assistant", "content": "Hello analyst."},
        {"role": "user", "content": "Again"},
    ]
    second = req("POST", "/assistant/agent", "analyst", json={"messages": history, "conversation_id": cid})
    assert second.json()["conversation_id"] == cid
    listed = req("GET", "/assistant/conversations", "analyst").json()
    assert [(c["id"], c["title"], c["messages"]) for c in listed] == [(cid, "Hi there", 4)]
    saved = req("GET", f"/assistant/conversations/{cid}", "analyst").json()["messages"]
    assert [(m["role"], m["content"]) for m in saved] == [
        ("user", "Hi  there"),
        ("assistant", "Hello analyst."),
        ("user", "Again"),
        ("assistant", "Still here."),
    ]
    assert saved[1]["model"] == "tiny:1b" and saved[1]["steps"] == [] and saved[1]["proposals"] == []

    # Private to the owner: another user can neither read, continue nor delete it.
    assert req("GET", "/assistant/conversations", "viewer").json() == []
    assert req("GET", f"/assistant/conversations/{cid}", "viewer").status_code == 404
    other = req("POST", "/assistant/agent", "viewer", json={"messages": history, "conversation_id": cid})
    assert other.status_code == 404
    assert req("DELETE", f"/assistant/conversations/{cid}", "viewer").status_code == 404
    assert req("DELETE", f"/assistant/conversations/{cid}", "analyst").status_code == 204
    assert req("GET", "/assistant/conversations", "analyst").json() == []


def test_unsaved_turn_and_missing_conversation(env):
    req = env["req"]
    env["local"].script = [{"content": "Off the record."}]
    r = req("POST", "/assistant/agent", "analyst", json={"messages": [{"role": "user", "content": "x"}], "save": False})
    assert r.json()["conversation_id"] is None and r.json()["answer"] == "Off the record."
    assert req("GET", "/assistant/conversations", "analyst").json() == []
    r = req(
        "POST",
        "/assistant/agent",
        "analyst",
        json={"messages": [{"role": "user", "content": "x"}], "conversation_id": "nope"},
    )
    assert r.status_code == 404


def test_stream_reports_each_step_then_the_saved_turn(env):
    env["local"].script = [
        call("list_tables", {"namespace": "gld_sales"}),
        call("run_sql", {"sql": "SELECT count(*) AS n FROM lakehouse.gld_sales.fct_orders"}, "c2"),
        {"content": "42 orders."},
    ]
    r = env["req"](
        "POST", "/assistant/agent/stream", "analyst", json={"messages": [{"role": "user", "content": "Count"}]}
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    events = _events(r.text)
    assert [e for e, _ in events] == ["step", "step", "turn"]
    assert events[0][1] == {"tool": "list_tables", "arguments": {"namespace": "gld_sales"}, "ok": True}
    turn = events[-1][1]
    assert turn["answer"] == "42 orders." and turn["conversation_id"] and len(turn["steps"]) == 2
    assert ("analyst", "allowed", "Count") in _audit("assistant.agent")


def test_stream_reports_a_model_failure_as_an_error_event(env):
    env["local"].status = 500
    r = env["req"](
        "POST", "/assistant/agent/stream", "analyst", json={"messages": [{"role": "user", "content": "Count"}]}
    )
    assert r.status_code == 200
    events = _events(r.text)
    assert [e for e, _ in events] == ["error"] and events[0][1]["status"] == 502
    assert env["req"]("GET", "/assistant/conversations", "analyst").json() == []


def test_a_model_that_keeps_making_the_same_call_has_to_answer(env):  # ADR-0076
    from openlakehouse.agent import ANSWER_NOW, MAX_SAME_CALL

    tables = call("list_tables", {"namespace": "gld_sales"})
    env["local"].script = [*[tables] * MAX_SAME_CALL, {"content": "There is one table."}]
    out = env["turn"]("viewer", "Which tables are there?").json()
    assert out["answer"] == "There is one table." and len(out["steps"]) == MAX_SAME_CALL
    *_, before, last = env["local"].requests
    assert before["tools"] == last["tools"]
    assert last["messages"][-1] == {"role": "user", "content": ANSWER_NOW}
    results = [m["content"] for m in last["messages"] if m["role"] == "tool"]
    assert [r.startswith("You made exactly this call") for r in results] == [False, False, True, True]


def test_a_query_written_into_the_answer_gets_a_card(env):  # ADR-0077
    text = "Here it is:\n```sql\nSELECT count(*) AS n\nFROM lakehouse.gld_sales.fct_orders;\n```"
    env["local"].script = [{"content": text}]
    out = env["turn"]("analyst", "Suggest a query that counts the orders").json()
    assert out["answer"] == text
    (card,) = out["proposals"]
    assert card == {
        "kind": "query",
        "title": "Query from the answer",
        "sql": "SELECT count(*) AS n\nFROM lakehouse.gld_sales.fct_orders",
    }
    assert env["sql"][-1][0].startswith("EXPLAIN ")  # planned as the user, not run


def test_only_new_queries_that_the_engine_accepts_get_a_card(env):
    mine = "SELECT 1 AS n"
    blocks = [mine, "DELETE FROM lakehouse.gld_sales.fct_orders", "SELEC 2"]
    env["local"].script = [{"content": "\n".join(f"```sql\n{b}\n```" for b in blocks)}]
    assert env["turn"]("analyst", f"What does {mine} do?").json()["proposals"] == []
    query = call("propose_query", {"title": "One", "sql": "SELECT 1 AS n"})
    env["local"].script = [query, {"content": "```sql\nSELECT 2 AS n\n```"}]
    out = env["turn"]("analyst", "Write me a query").json()
    assert [x["title"] for x in out["proposals"]] == ["One"]  # the model proposed one itself


def test_an_offer_to_propose_becomes_a_proposal(env):  # ADR-0078, ADR-0085
    from openlakehouse.agent import DO_IT, PROPOSE_NOW

    offer = {"content": "It ran on 2026-12-10. If so, please confirm and I'll propose a new run."}
    run = call("propose_pipeline_run", {"pipeline": "markets_medallion", "reason": "stale"})
    env["local"].script = [offer, run, {"content": "I proposed the run."}]
    out = env["turn"]("engineer", "Reload the markets data").json()
    assert [x["kind"] for x in out["proposals"]] == ["pipeline_run"] and out["answer"] == "I proposed the run."
    insisted = DO_IT.format(question="Reload the markets data")
    assert env["local"].requests[1]["messages"][-1] == {"role": "user", "content": insisted}
    env["local"].script = [offer, offer]  # asked once only
    out = env["turn"]("engineer", "When did it run?").json()
    assert out["answer"] == offer["content"] and out["proposals"] == []
    assert env["local"].requests[-1]["messages"][-1] == {"role": "user", "content": PROPOSE_NOW}


def test_a_note_does_not_stand_in_for_what_was_asked(env):
    note = call("propose_memory", {"note": "Loads the markets data often"})
    offer = {"content": "Would you like me to propose a new run?"}
    run = call("propose_pipeline_run", {"pipeline": "markets_medallion"}, "c2")
    env["local"].script = [note, offer, run, {"content": "I proposed the run."}]
    out = env["turn"]("engineer", "Reload the markets data").json()
    assert [x["kind"] for x in out["proposals"]] == ["memory", "pipeline_run"]
    env["local"].script = [note, offer]
    out = env["turn"]("engineer", "Remember that I load the markets data often").json()
    assert [x["kind"] for x in out["proposals"]] == ["memory"] and out["answer"] == offer["content"]


@pytest.mark.parametrize(
    ("text", "offers"),
    [
        ("Would you like me to propose running the pipeline now?", True),
        ("Run it manually using `propose_pipeline_run`.", True),
        ("Do you want me to run the pipeline again (you'll need to approve it)?", True),
        ("I can propose to undo this change. Would you like me to do that?", True),
        ("I need to propose a model edit. Would you like me to proceed with reverting it?", True),
        ("Would you like me to:\n1. Load it into a table named `stores`\n2. Load it into another one?", True),
        ("I proposed a run; approve it to refresh the table.", False),
        ("It failed on amount_usd. Would you like more detail?", False),
        ("Would you like more detail? The proposed budget is 3.", False),
    ],
)
def test_offers_are_told_from_answers(text, offers):
    from openlakehouse.agent import OFFER

    assert bool(OFFER.search(text)) is offers


WORST = "Is it getting more dangerous to drive in America, and which state is the worst?"


@pytest.mark.parametrize(
    ("question", "text", "open_"),
    [
        (WORST, "Mississippi. Would you like me to analyze if driving safety is getting worse?", True),
        (WORST, "Mississippi. I'd need to query more years to see if it is getting worse.", True),
        (WORST, "It is getting safer. Mississippi is the worst. Would you like a chart?", False),
        (WORST, "It is getting safer. Mississippi is the worst. Would you like me to look at vehicle recalls?", False),
        (
            "Which state is the worst to drive in?",
            "Mississippi. Shall I look at which state is the best to drive in?",
            False,
        ),
        (
            "What is the rent in Austin? And how did it change?",
            "1,740 dollars. Shall I look at how the rent changed?",
            True,
        ),
    ],
)
def test_a_part_that_is_put_off_is_told_from_a_courtesy(question, text, open_):  # ADR-0233
    from openlakehouse.asked import left_open

    assert bool(left_open(question, text)) is open_


def test_the_other_half_of_a_question_is_answered_too(env):  # ADR-0233
    look = call("list_pipelines", {})
    half = {"content": "Mississippi is the worst. Would you like me to analyze if driving is getting worse?"}
    whole = {"content": "It is getting safer, and Mississippi is the worst state."}
    env["local"].script = [look, half, call("run_sql", {"sql": "SELECT 1 AS n"}, "c2"), whole]
    assert env["turn"]("analyst", WORST).json()["answer"] == whole["content"]
    said = env["local"].requests[2]["messages"][-1]
    assert said["role"] == "user" and "driving is getting worse" in said["content"] and WORST in said["content"]
    env["local"].script = [look, half, half]  # it is asked once
    assert env["turn"]("analyst", WORST).json()["answer"] == half["content"]


def test_a_second_ranking_is_looked_up(env, monkeypatch):  # ADR-0236
    from openlakehouse import agent, asked

    second = "SELECT 2 AS n ORDER BY work_from_home_pct DESC LIMIT 5"
    monkeypatch.setattr(asked, "second_list", lambda *a: ("work_from_home_pct", second))
    first = call("run_sql", {"sql": "SELECT 1 AS n ORDER BY commute_minutes DESC LIMIT 5"})
    wrong, right = {"content": "Both are Poinciana."}, {"content": "Poinciana, and Berkeley."}
    question = "Which cities have the longest commute, and where do most people work from home?"
    env["local"].script = [first, wrong, call("run_sql", {"sql": second}, "c2"), right]
    assert env["turn"]("analyst", question).json()["answer"].startswith(right["content"])
    asks = [r["messages"][-1] for r in env["local"].requests]
    assert second in asks[1]["content"] and "do not say which are first in work_from_home_pct" in asks[1]["content"]
    assert asks[2] == {"role": "user", "content": agent.SECOND_NOW.format(column="work_from_home_pct", sql=second)}
    env["local"].requests.clear()
    env["local"].script = [first, call("run_sql", {"sql": second}, "c2"), right]  # it looked by itself
    assert env["turn"]("analyst", question).json()["answer"].startswith(right["content"])
    assert len(env["local"].requests) == 3


def test_a_claim_to_have_changed_something_goes_back(env):  # ADR-0081
    from openlakehouse.agent import NOT_CHANGED, NOTHING_DONE

    claim = {"content": "I've documented the amount column."}
    honest = {"content": "I cannot do that: an engineer can."}
    env["local"].script = [claim, honest]
    assert env["turn"]("viewer", "Document the amount column").json()["answer"] == honest["content"]
    assert env["local"].requests[-1]["messages"][-1] == {"role": "user", "content": NOTHING_DONE}
    env["local"].script = [claim, claim]  # it insists, so the user is told
    out = env["turn"]("viewer", "Document the amount column").json()
    assert out["answer"] == f"{claim['content']}\n\n{NOT_CHANGED}"
    query = call("propose_query", {"title": "One", "sql": "SELECT 1 AS n"})
    env["local"].script = [query, {"content": "I created a query for you."}]  # there is something to show
    assert env["turn"]("viewer", "Write a query").json()["answer"] == "I created a query for you."


@pytest.mark.parametrize(
    ("text", "claims"),
    [
        ("I have successfully updated the description.", True),
        ("I started the pipeline.", True),
        ("I've proposed a schedule.", False),
        ("The table was created on Monday.", False),
        ("I found that the column was removed.", False),
    ],
)
def test_claims_are_told_from_answers(text, claims):
    from openlakehouse.agent import CLAIM

    assert bool(CLAIM.search(text)) is claims


def test_a_table_name_is_replaced_by_its_alias():
    from openlakehouse.agent import _with_alias

    sql = "SELECT d.x, SUM(fct_orders.amount) FROM g.fct_orders AS f JOIN g.d AS d ON f.c = d.c GROUP BY d.x"
    assert _with_alias(sql, "fct_orders") == sql.replace("fct_orders.amount", "f.amount")
    assert _with_alias("SELECT t.a FROM g.t", "t") is None  # no alias
    assert _with_alias("SELECT t.a FROM g.t x JOIN g.t y ON x.a = y.a", "t") is None  # which one?
    assert _with_alias("SELECT FROM WHERE (", "t") is None


def test_a_single_row_is_also_given_in_words(env):
    env["local"].script = [call("run_sql", {"sql": "SELECT count(*) AS n FROM t"}), {"content": "42 orders."}]
    env["turn"]("analyst", "How many orders?")
    (result,) = [m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"]
    assert result.endswith("The result: n = 42.")


def test_a_call_that_already_worked_is_not_worth_repeating(env):
    from openlakehouse.agent import SAME_CALL

    tables = call("list_tables", {"namespace": "gld_sales"})
    query = call("propose_query", {"title": "One", "sql": "SELECT 1 AS n"})
    env["local"].script = [tables, tables, query, query, {"content": "I proposed a query."}]
    out = env["turn"]("viewer", "Write me a query").json()
    first, second, proposed, again = [
        m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"
    ]
    assert SAME_CALL not in first and second == f"{first}\n{SAME_CALL}"
    assert proposed.startswith("Proposed.") and "already proposed" in again
    assert [p["title"] for p in out["proposals"]] == ["One"]  # one card, not two


def test_a_table_without_its_catalog_is_understood():  # ADR-0148
    from openlakehouse.agent import _with_catalog

    sql = "SELECT c.name -- by country\nFROM gld_a.fct f JOIN \"gld_a\".dim c USING (code) WHERE x = 'gld_a.fct'"
    right = sql.replace("FROM gld_a", "FROM lakehouse.gld_a").replace('JOIN "', 'JOIN lakehouse."')
    assert _with_catalog(sql) == right == _with_catalog(right)
    for same in (
        "WITH t AS (SELECT 1 AS a) SELECT * FROM t",
        "SELECT * FROM information_schema.tables",
        "SELECT x FROM lakehouse.a.t t, t.items",  # a list in a column, not a table
        "SELECT FROM WHERE (",
    ):
        assert _with_catalog(same) == same
