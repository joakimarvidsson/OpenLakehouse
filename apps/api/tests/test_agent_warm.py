"""Warming the local model (ADR-0063): the Assistant page has the local model read the instructions and tools ahead of
the first question; a question waits for its own warm-up; cloud providers are never warmed."""

from __future__ import annotations

import re
import threading
import time

import httpx
import pytest
from test_agent import call, env  # noqa: F401 — the agent test fixture


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    from openlakehouse import llm

    monkeypatch.setattr(llm, "_warm_done", {})
    monkeypatch.setattr(llm, "_warm_running", None)


def _settle():
    from openlakehouse import llm

    for _ in range(500):
        if llm._warm_running is None:
            return
        time.sleep(0.01)
    raise AssertionError("the warm-up did not end")


def _warm(env, role="analyst"):  # noqa: F811
    r = env["req"]("POST", "/assistant/agent/warm", role)
    assert r.status_code == 202, r.text
    return r.json()["started"]


def test_the_warmed_prompt_is_the_start_of_the_real_one(env):  # noqa: F811
    assert _warm(env) is True
    _settle()
    env["local"].script = [{"content": "Which orders do you mean?"}]
    env["turn"]("analyst", "How many orders?")
    warmed, asked = env["local"].requests
    assert warmed["max_tokens"] == 1 and "max_tokens" not in asked
    assert warmed["tools"] == asked["tools"] and warmed["messages"][0] == asked["messages"][0]
    assert {k: v for k, v in warmed.items() if k not in ("messages", "max_tokens")} == {
        k: v for k, v in asked.items() if k != "messages"
    }
    assert _warm(env) is False  # done moments ago
    assert _warm(env, "viewer") is True  # another role has other tools
    _settle()


def test_people_with_the_same_role_share_the_prompt(env):  # noqa: F811
    from openlakehouse import agent
    from openlakehouse.security import Principal

    a, b = (Principal(id=i, username=f"user-{i}", role="analyst") for i in ("1", "2"))
    tools = agent.tool_specs(a)
    assert agent._system(a, tools) == agent._system(b, tools) and "user-1" not in agent._system(a, tools)


def test_the_instructions_name_only_tools_the_model_is_offered(control_db):  # ADR-0076
    from openlakehouse import agent
    from openlakehouse.security import Principal

    sizes = {}
    for role in ("viewer", "analyst", "engineer", "admin"):
        p = Principal(id="1", username="u", role=role)
        for unattended in (False, True):
            tools = agent.tool_specs(p, drafts_too=True)
            tools = [t for t in tools if not (unattended and t["function"]["name"].startswith("propose"))]
            text = agent._system(p, tools)
            named = agent._all_tool_names() & set(re.findall(r"\w+", text))
            assert named and named <= {t["function"]["name"] for t in tools}, role
            assert "You cannot change anything yourself" in text and "Be brief and concrete" in text
            sizes[role, unattended] = len(text)
            assert ("an engineer can" in text) is (role in ("viewer", "analyst") and not unattended)  # ADR-0079
    assert sizes["viewer", False] < sizes["analyst", False] < sizes["engineer", False]
    assert sizes["engineer", True] < sizes["engineer", False]
    full = agent.SYSTEM.format(role="engineer")
    p = Principal("1", "u", "engineer")
    said = "Define a metric, label the rows, load the file, show the lineage, train a model"
    everything = agent.tool_specs(p, said, drafts_too=True)
    rule = "- When the user wants something made, changed or scheduled and you have no tool for it, call "
    rule += f"{agent.MORE_TOOLS} first.\n"
    assert agent._system(p, everything).startswith(full.replace(rule, "")) and rule in full
    short = agent._system(p, agent.tool_specs(p, "How many orders?"))  # no rule for either without the words
    for tool in (
        "propose_metric",
        "propose_ai_columns",
        "propose_load_files",
        "list_files",
        "column_lineage",
        "propose_training",
    ):
        assert tool in full and tool not in short


def test_the_agent_knows_the_date_after_everything_that_stays_the_same(control_db, monkeypatch):  # ADR-0080
    from datetime import date

    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    p = Principal(id="1", username="u", role="analyst")
    tools = agent.tool_specs(p)
    monkeypatch.setattr(agent, "_today", lambda: date(2026, 12, 23))
    text = agent._system(p, tools)
    assert text.endswith("\nToday is Wednesday, 2026-12-23 (UTC).\n")
    monkeypatch.setattr(agent, "_today", lambda: date(2026, 12, 24))
    assert agent._system(p, tools).split("\nToday is ")[0] == text.split("\nToday is ")[0]
    with evals.fake_tools(evals.Lake()):
        assert "Friday, 2026-12-18" in agent._system(p, tools)
    assert "2026-12-24" in agent._system(p, tools)


def test_a_question_waits_for_its_own_warm_up_only(env, monkeypatch):  # noqa: F811
    from openlakehouse import llm

    release, order = threading.Event(), []
    real = httpx.post

    def post(url, json=None, **kw):
        if json.get("max_tokens") == 1:
            release.wait(10)
            order.append("warm")
        else:
            order.append("ask")
        return real(url, json=json, **kw)

    monkeypatch.setattr(llm.httpx, "post", post)
    assert _warm(env) is True
    assert _warm(env, "viewer") is False  # one at a time
    llm.complete([{"role": "user", "content": "draft SQL"}])  # another prompt does not wait
    assert order == ["ask"]
    t = threading.Thread(target=lambda: env["turn"]("analyst", "How many orders?"))
    t.start()
    time.sleep(0.3)
    assert order == ["ask"]
    release.set()
    t.join(10)
    assert order == ["ask", "warm", "ask"]


def test_a_failed_warm_up_is_silent_and_retried(env):  # noqa: F811
    env["local"].status = 500
    assert _warm(env) is True
    _settle()
    env["local"].status = 200
    assert _warm(env) is True
    _settle()


def test_cloud_providers_are_never_warmed(env, monkeypatch):  # noqa: F811
    from openlakehouse.config import get_settings

    monkeypatch.delenv("OLH_ASSISTANT_URL")
    monkeypatch.setenv("OLH_ASSISTANT_FALLBACKS", "openrouter")
    monkeypatch.setenv("OLH_ASSISTANT_OPENROUTER_API_KEY", "k")
    get_settings.cache_clear()
    assert _warm(env) is False
    assert env["local"].requests == []


def test_a_question_does_not_read_the_tools_for_drafts(control_db):  # ADR-0219
    import json

    from openlakehouse import agent, evals
    from openlakehouse.security import Principal

    p = Principal("1", "u", "engineer")

    def offered(text):
        return {t["function"]["name"] for t in agent.tool_specs(p, text)}

    def size(tools):
        return len(agent._system(p, tools)) + len(json.dumps(tools))

    asked = agent.tool_specs(p, "How many orders?")
    assert size(asked) < 0.6 * size(agent.tool_specs(p, "", drafts_too=True))
    assert {"propose_query", "propose_pipeline_run", "run_sql", agent.MORE_TOOLS} <= offered("How many orders?")
    assert agent.MORE_TOOLS in agent._system(p, asked)
    # The words of the questions that need them do bring them, and those of most others do not.
    needed = {
        "keep_fresh",
        "schedule",
        "ask_daily",
        "add_tests",
        "describe_column",
        "draft_model",
        "edit_model",
        "undo_edit",
    }
    needed |= {"fix_model", "draft_dashboard", "draft_notebook", "add_widget", "change_widget"}
    seen, long, short = set(), 0, 0
    for case in evals.CASES:
        for prompt in case.prompts:
            drafts = agent.DRAFT_TOOLS <= offered(prompt)
            if case.id in needed:
                seen.add(case.id)
                assert drafts and agent.MORE_TOOLS not in offered(prompt), prompt
            elif case.category != "proposal":
                long, short = long + drafts, short + (not drafts)
    assert seen == needed, needed - seen
    assert long < short / 5, (long, short)


def test_the_model_can_get_the_tools_for_drafts_itself(env):  # noqa: F811
    from openlakehouse import agent

    names = lambda r: {t["function"]["name"] for t in r["tools"]}  # noqa: E731
    env["local"].script = [call(agent.MORE_TOOLS, {}), {"content": "Which columns?"}]
    out = env["turn"]("engineer", "I would like the revenue on a page").json()
    first, second = env["local"].requests[-2:]
    assert agent.MORE_TOOLS in names(first) and not agent.DRAFT_TOOLS & names(first)
    assert agent.DRAFT_TOOLS <= names(second) and agent.MORE_TOOLS not in names(second)
    assert "call propose_dashboard" in second["messages"][0]["content"]
    assert out["steps"][0]["ok"] and out["answer"].startswith("Which columns?")
    # An answer that offers a draft brings them, too.
    env["local"].script = [{"content": "Shall I propose a dashboard for that?"}, {"content": "Here it is."}]
    env["turn"]("engineer", "Show the revenue nicely")
    assert agent.DRAFT_TOOLS <= names(env["local"].requests[-1])


@pytest.mark.parametrize(
    "question, asked",
    [
        ("Which countries host the most refugees, and where do they come from?", False),
        ("Which countries are the origin of most refugees?", False),
        ("Where does total_usd in fct_orders come from?", True),
        ("Where does the number of visits come from?", True),
        ("What is the origin of this column?", True),
    ],
)
def test_where_people_come_from_is_no_question_about_columns(control_db, question, asked):
    from openlakehouse import agent
    from openlakehouse.security import Principal

    tools = agent.tool_specs(Principal("1", "u", "engineer"), question)
    assert ("column_lineage" in {t["function"]["name"] for t in tools}) is asked
