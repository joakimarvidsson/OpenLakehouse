"""Agent proposals for schedules, data tests and descriptions (ADR-0065): engineers only, checked like the routes that
carry them out, and nothing changes until the user calls that route."""

from __future__ import annotations

import pytest
from test_actions import _model, auth, env  # noqa: F401 — the runner and catalog fixture
from test_agent import ScriptedModel, call


@pytest.fixture
def agent(env, monkeypatch):  # noqa: F811
    from openlakehouse.config import get_settings
    from openlakehouse.routers import pipelines as pipeline_routes

    monkeypatch.setattr(pipeline_routes, "list_pipelines", lambda p, db: [{"name": "daily_prices"}])
    m = ScriptedModel()
    for k in ("FALLBACKS", "CLOUD_ROWS", "OPENROUTER_API_KEY"):
        monkeypatch.delenv(f"OLH_ASSISTANT_{k}", raising=False)
    monkeypatch.setenv("OLH_ASSISTANT_URL", m.url)
    monkeypatch.setenv("OLH_ASSISTANT_MODEL", "tiny:1b")
    get_settings.cache_clear()

    def ask(tool, args, user="ana"):
        """One tool call by the agent of ``user``: (proposals, what the model was told)."""
        m.script = [call(tool, args), {"content": "done"}]
        body = {"messages": [{"role": "user", "content": "change the model"}]}
        r = env["client"].post("/api/assistant/agent", json=body, headers=auth(env, user))
        assert r.status_code == 200, r.text
        told = next(x["content"] for x in m.requests[-1]["messages"] if x["role"] == "tool")
        return r.json()["proposals"], told

    yield {**env, "ask": ask, "model": m}
    m.server.shutdown()


@pytest.mark.parametrize(
    "tool",
    [
        "propose_model",
        "propose_model_edit",
        "propose_dashboard",
        "propose_dashboard_widget",
        "propose_schedule",
        "propose_model_tests",
        "propose_table_docs",
    ],
)
def test_missing_arguments_go_back_to_the_model_and_do_not_fail_the_turn(agent, tool):
    proposals, told = agent["ask"](tool, {})
    assert proposals == [] and told.startswith("Error"), told


SCHEDULE = {
    "name": "Morning prices",
    "pipeline": "daily_prices",
    "cron": "0  6 * * 1-5",
    "timezone": "Europe/Stockholm",
}


def test_only_engineers_get_the_tools(agent):
    tools = ("propose_schedule", "propose_model_tests", "propose_table_docs")
    for user, has in (("ana", True), ("vic", False)):
        for t in tools:
            proposals, told = agent["ask"](t, {}, user)
            assert proposals == [] and told.startswith("Error"), told
            assert ("unknown tool" in told) is not has
        offered = {t["function"]["name"] for t in agent["model"].requests[-2]["tools"]}
        assert set(tools) <= offered if has else not set(tools) & offered


def test_a_schedule_is_checked_and_created_only_by_the_user(agent):
    from openlakehouse.db import Schedule, session_scope

    for change, msg in (
        ({"pipeline": "nope"}, "unknown pipeline"),
        ({"cron": "every day"}, "Error"),
        ({"timezone": "Mars/Base"}, "Error"),
        ({"params": {"nope": 1}}, "nope"),
        ({"name": "!"}, "name"),
    ):
        proposals, told = agent["ask"]("propose_schedule", {**SCHEDULE, **change})
        assert proposals == [] and told.startswith("Error") and msg in told, told
    (p,), _ = agent["ask"]("propose_schedule", SCHEDULE)
    assert (p["kind"], p["cron"], p["timezone"]) == ("schedule", "0 6 * * 1-5", "Europe/Stockholm")
    assert p["next_run_at"]
    with session_scope() as db:
        assert db.query(Schedule).count() == 0
    body = {k: p[k] for k in ("name", "pipeline", "cron", "timezone", "params")}
    assert agent["client"].post("/api/schedules", json=body, headers=auth(agent)).status_code == 201
    _, told = agent["ask"]("propose_schedule", SCHEDULE)
    assert "already exists" in told
    # Without a name it gets the pipeline's, with a number when that is taken.
    unnamed = {k: v for k, v in SCHEDULE.items() if k != "name"}
    (p,), _ = agent["ask"]("propose_schedule", unnamed)
    assert p["name"] == "daily_prices"
    assert (
        agent["client"].post("/api/schedules", json={**body, "name": p["name"]}, headers=auth(agent)).status_code == 201
    )
    (p,), _ = agent["ask"]("propose_schedule", unnamed)
    assert p["name"] == "daily_prices 2"


def test_model_tests_are_checked_and_added_to_what_is_there(agent):
    from openlakehouse.db import SqlModel, session_scope

    _model()
    args = {"project": "markets", "model": "daily_close"}
    unique, floor = {"type": "unique", "column": "symbol"}, {"type": "expression", "expression": "close_usd >= 0"}
    for change, msg in (
        ({"project": "nope"}, "unknown project"),
        ({"model": "nope"}, "its models are ['daily_close']"),
        ({"tests": [{"type": "unique", "column": "volume"}]}, "not an output column"),
        ({"tests": "unique"}, "at least one test"),
        ({"tests": [{"type": "not_null", "column": "symbol"}]}, "already has"),
    ):
        proposals, told = agent["ask"]("propose_model_tests", {**args, "tests": [unique], **change})
        assert proposals == [] and msg in told, told
    (p,), _ = agent["ask"]("propose_model_tests", {**args, "tests": [{"type": "not_null", "column": "symbol"}, unique]})
    assert p == {"kind": "model_tests", **args, "tests": [unique]}
    url = "/api/projects/markets/models/daily_close"
    # Somebody adds another test before the user confirms: both are kept, and confirming twice adds nothing.
    for add in ([floor], p["tests"], p["tests"]):
        assert agent["client"].put(url, json={"add_tests": add}, headers=auth(agent)).status_code == 200
    with session_scope() as db:
        assert [t["type"] for t in db.query(SqlModel).one().tests] == ["not_null", "expression", "unique"]
    many = [{"type": "min_rows", "min_rows": n} for n in range(1, 50)]
    assert agent["client"].put(url, json={"add_tests": many}, headers=auth(agent)).status_code == 422
    assert agent["client"].put(url, json={"add_tests": [unique]}, headers=auth(agent, "vic")).status_code == 403


def test_descriptions_are_checked_and_refused_when_they_changed_meanwhile(agent):
    where = {"namespace": "gld_markets", "table": "daily_close"}
    for change, msg in (
        ({"table": "nope", "comment": "x"}, "not found"),
        ({"columns": {"volume": "x"}}, "unknown columns ['volume']"),
        ({"columns": {"close_usd": " "}}, "nothing would change"),
    ):
        proposals, told = agent["ask"]("propose_table_docs", {**where, **change})
        assert proposals == [] and msg in told, told
    args = {**where, "comment": "Daily  closing prices", "columns": {"close_usd": "Close in USD", "symbol": ""}}
    (p,), _ = agent["ask"]("propose_table_docs", args)
    assert p == {
        "kind": "table_docs",
        **where,
        "comment": "Daily closing prices",
        "columns": {"close_usd": "Close in USD"},
        "base": {"close_usd": "", "": ""},
    }
    assert "comment" not in agent["cat"].load_table("gld_markets.daily_close").properties
    url = "/api/catalog/tables/gld_markets/daily_close/docs"
    body = {"comment": p["comment"], "columns": p["columns"], "expected": p["base"]}
    assert agent["client"].put(url, json=body, headers=auth(agent)).status_code == 200
    tbl = agent["cat"].load_table("gld_markets.daily_close")
    assert tbl.properties["comment"] == p["comment"] and tbl.schema().find_field("close_usd").doc == "Close in USD"
    r = agent["client"].put(url, json=body, headers=auth(agent))
    assert r.status_code == 409 and "changed since this draft" in r.json()["detail"]
    # Only what changes is proposed the next time.
    (p,), _ = agent["ask"]("propose_table_docs", {**args, "comment": "Prices"})
    assert (p["comment"], p["columns"], p["base"]) == ("Prices", {}, {"": "Daily closing prices"})
