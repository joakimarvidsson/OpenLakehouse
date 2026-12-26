"""Checked answers (ADR-0113): an engineer confirms the query for a question, and the assistant uses it."""

from __future__ import annotations

import pytest
from openlakehouse import checked, llm, semantic
from openlakehouse.db import RestrictedSchema, SavedQuery, session_scope
from openlakehouse.security import Principal
from test_agent import call
from test_metric_defs import agent, lake  # noqa: F401 - fixtures

ACTIVE = (
    "SELECT count(*) AS active FROM (SELECT country FROM lakehouse.gld_sales.orders\n"
    "WHERE status = 'paid' -- void ones do not count\nGROUP BY country) t"
)
QUESTION = "How many active countries do we have?"


@pytest.fixture
def saved(lake):  # noqa: F811
    r = lake["req"]("POST", "/sql/saved", "analyst", json={"name": "Active countries", "sql": ACTIVE})
    assert r.status_code == 201 and r.json()["question"] is None
    url = f"/sql/saved/{r.json()['id']}"

    def confirm(question=QUESTION, role="engineer"):
        return lake["req"]("PUT", f"{url}/question", role, json={"question": question})

    return {**lake, "url": url, "confirm": confirm}


def test_the_assistant_gets_the_checked_query_and_says_that_it_used_it(saved):
    local, turn = saved["local"], saved["turn"]
    local.script = [{"content": "I do not know."}]
    turn("analyst", QUESTION)
    assert "An engineer checked" not in local.requests[-1]["messages"][0]["content"]

    r = saved["confirm"]("  How many active\ncountries do we have? ")
    assert r.status_code == 200, r.text
    assert (r.json()["question"], r.json()["checked_by"]) == (QUESTION, "engineer")

    same = ACTIVE.replace("\n", " ").replace("-- void ones do not count ", "").lower() + ";"  # layout does not matter
    local.script = [call("run_sql", {"sql": same}), {"content": "2 countries are active."}]
    body = {"messages": [{"role": "user", "content": "What is the number of active countries?"}], "save": True}
    out = saved["req"]("POST", "/assistant/agent", "analyst", json=body).json()
    assert "GROUP BY country" in local.requests[-1]["messages"][0]["content"]
    (used,) = out["checked"]
    assert (used["name"], used["question"], used["checked_by"]) == ("Active countries", QUESTION, "engineer")
    kept = saved["req"]("GET", f"/assistant/conversations/{out['conversation_id']}", "analyst").json()
    assert kept["messages"][-1]["checked"] == out["checked"]

    local.script = [call("run_sql", {"sql": ACTIVE.replace("paid", "void")}), {"content": "1 country."}]
    assert turn("analyst", QUESTION).json()["checked"] == []  # a changed query is not the checked one
    local.script = [{"content": "Hello."}]
    turn("analyst", "Which pipelines failed today?")
    assert "An engineer checked" not in local.requests[-1]["messages"][0]["content"]
    local.script = [{"content": "You need more rights."}]
    turn("viewer", QUESTION)  # cannot run SQL
    assert "An engineer checked" not in local.requests[-1]["messages"][0]["content"]


def test_only_engineers_confirm_and_only_queries_that_work(saved):
    assert saved["confirm"](role="analyst").status_code == 403
    assert "Write the question" in saved["confirm"]("how many?").json()["detail"]
    assert "longer than 300" in saved["confirm"]("active " * 60).json()["detail"]
    url = saved["url"]
    for sql, why in (
        ("SELECT nope FROM lakehouse.gld_sales.orders", "nope"),
        ("DELETE FROM lakehouse.gld_sales.orders", "read-only"),
        ("SELECT 1 -- " + "x" * checked.MAX_SQL, "longer than 6000"),
    ):
        assert saved["req"]("PATCH", url, "analyst", json={"sql": sql}).status_code == 200
        r = saved["confirm"]()
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    assert saved["req"]("PUT", "/sql/saved/none/question", "engineer", json={"question": "x"}).status_code == 404
    assert saved["req"]("DELETE", "/sql/saved/none/question", "engineer").status_code == 404
    assert checked.everything() == []


def test_new_sql_has_to_be_checked_again(saved):
    saved["confirm"]()
    r = saved["req"]("PATCH", saved["url"], "analyst", json={"name": "Active", "sql": ACTIVE.replace("\n", "  \n")})
    assert r.json()["question"] == QUESTION  # the same query
    r = saved["req"]("PATCH", saved["url"], "analyst", json={"sql": ACTIVE.replace("paid", "void")})
    assert (r.json()["question"], r.json()["checked_by"], r.json()["checked_at"]) == (None, None, None)
    saved["confirm"]()
    assert saved["req"]("DELETE", f"{saved['url']}/question", "analyst").status_code == 403
    assert saved["req"]("DELETE", f"{saved['url']}/question", "engineer").json()["question"] is None
    assert len(saved["req"]("GET", "/sql/saved", "analyst").json()) == 1  # the query itself stays


def test_a_checked_query_that_stopped_working_is_shown(saved):
    saved["confirm"]()
    get = lambda role: saved["req"]("GET", "/sql/saved/broken", role)  # noqa: E731
    assert get("analyst").status_code == 403 and get("engineer").json() == []
    with session_scope() as db:  # as if the column was renamed afterwards
        db.query(SavedQuery).one().sql = ACTIVE.replace("status", "state")
        db.commit()
    (b,) = get("engineer").json()
    assert b["question"] == QUESTION and "state" in b["error"]


def test_queries_on_restricted_schemas_stay_out(saved):
    saved["confirm"]()
    assert len(checked.everything()) == 1
    with session_scope() as db:
        db.add(RestrictedSchema(name="gld_sales", created_by="root"))
        db.commit()
    assert checked.everything() == []  # restricted after it was confirmed
    assert "never reads restricted schemas: gld_sales" in saved["confirm"]().json()["detail"]


def test_connected_apps_find_them(saved):
    from openlakehouse.routers import mcp

    saved["confirm"]()
    p = Principal("a", "ann", "analyst")

    def find(**args):
        res = mcp.call_tool(p, {"name": "find_checked_queries", "arguments": args})
        return [q["question"] for q in res["structuredContent"]["queries"]]

    assert find() == [QUESTION] and find(question="number of active countries") == [QUESTION]
    assert find(question="revenue per month") == []
    assert "find_checked_queries" not in {t.name for t in mcp.visible_tools(Principal("v", "vic", "viewer"))}


def test_questions_are_compared_by_meaning_when_there_is_a_model(monkeypatch):
    def known(i, question):
        return checked.Checked(str(i), "n", question, "SELECT 1", "e")

    rows = [known(1, "What is our churn?"), known(2, "How much did we sell?"), known(3, "Revenue per country?")]
    asked = "How many customers left us?"
    monkeypatch.setattr(semantic, "vectors", lambda texts: [[1, 0], [0.9, 0.1], [0, 1], [0.8, 0.5]][: len(texts)])
    assert [c.id for c in checked.close_to(asked, rows)] == ["1", "3"]
    assert [c.id for c in checked.close_to(asked, rows, 1)] == ["1"]

    def none(texts):
        raise llm.ModelUnavailable("no model")

    monkeypatch.setattr(semantic, "vectors", none)
    assert checked.close_to(asked, rows) == []
    assert [c.id for c in checked.close_to("Show me the revenue for each country", rows)] == ["3"]
    assert checked.close_to("how many are there?", rows) == [] and checked.close_to(asked, []) == []
