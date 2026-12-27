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
            tools = [t for t in agent.tool_specs(p) if not (unattended and t["function"]["name"].startswith("propose"))]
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
    assert agent._system(
        p, agent.tool_specs(p, "Define a metric, label the rows, load the file, show the lineage, train a model")
    ).startswith(full)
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
