"""Data that a pipeline could load, but nobody has (ADR-0124)."""

from __future__ import annotations

import pytest
from openlakehouse import loadable
from openlakehouse.pipelines.base import Pipeline, Step
from openlakehouse.pipelines.execution import discover_pipelines


@pytest.fixture
def installed(monkeypatch):
    """The real pipelines of the platform, and a set of the tables that exist."""
    tables: set[str] = set()
    found = discover_pipelines()
    monkeypatch.setattr(loadable, "runner", lambda: type("R", (), {"pipelines": found}))
    monkeypatch.setattr(loadable, "_exists", lambda ident: ident in tables)
    return tables


@pytest.mark.parametrize(
    "question, pipeline",
    [
        ("How much corn did Brazil harvest last year?", "agriculture_medallion"),
        ("Show me the copper and nickel prices since 2020", "commodities_medallion"),
        ("What was the price of gold in November?", "commodities_medallion"),
        ("What is Bitcoin's funding rate?", "crypto_medallion"),
        ("Which listed companies in Texas have the highest net income?", "filings_medallion"),
        ("Plot the EUR/USD exchange rates", "markets_medallion"),
        ("Load the Numerai tournament data", "numerai_medallion"),
        ("Are hedge funds long or short in crude oil futures?", "positions_medallion"),
        ("How much did it rain in Seattle? Compare the temperatures.", "weather_medallion"),
        ("Are treasury yields rising?", "yields_medallion"),
        ("How much more do euro area bonds pay than last year?", "yields_medallion"),
        ("How high is the US national debt?", "debt_medallion"),
        ("Which country has the highest GDP per person?", "countries_medallion"),
        ("Compare the life expectancy in Japan and Sweden", "countries_medallion"),
        ("What do bond yields say about the economy?", "yields_medallion"),
    ],
)
def test_a_question_finds_the_pipeline_that_has_the_data(installed, question, pipeline):
    assert pipeline in [x["pipeline"] for x in loadable.fitting(question)]


@pytest.mark.parametrize(
    "question",
    [
        "How many orders are there in total?",
        "Which gold tables do we have?",
        "What is our net revenue in dollars?",
        "How many customers live in the US?",
        "Which pipelines failed last night?",
        "What was our refund rate last month?",
        "List the prices of our products",
        "",
    ],
)
def test_other_questions_get_no_hint(installed, question):
    assert loadable.fitting(question) == []


def test_loaded_data_is_not_offered_again(installed):
    question = "What does a government bond pay?"
    (found,) = loadable.fitting(question)
    assert found["would_build"] == ["gld_yields.dim_maturity", "gld_yields.fct_rate_day", "gld_yields.fct_curve_day"]
    installed.add("gld_yields.fct_rate_day")
    assert loadable.fitting(question) == []


def test_the_best_match_comes_first_and_the_list_is_short(monkeypatch):
    def pipeline(name: str, *topics: str) -> Pipeline:
        step = Step("s", "", lambda ctx: None, [], ["slv_x.t", f"gld_{name}.t"])
        return Pipeline(name, name, "", "x", [step], topics=topics)

    found = [
        pipeline("a", "corn"),
        pipeline("b", "corn", "corn price"),
        pipeline("c", "corn"),
        pipeline("d"),
        Pipeline("e", "", "", "x", [], topics=("corn",)),  # builds no Gold table, so nobody can tell if it has run
    ]
    monkeypatch.setattr(loadable, "runner", lambda: type("R", (), {"pipelines": {p.name: p for p in found}}))
    monkeypatch.setattr(loadable, "_exists", lambda ident: False)
    assert [x["pipeline"] for x in loadable.fitting("corn prices?")] == ["b", "a"]
    assert loadable.fitting("corn prices?")[0]["would_build"] == ["gld_b.t"]


def test_words_meet_in_singular_and_plural_and_only_whole(installed):
    assert loadable.words("Bond yields, T-bills & currencies of the USS") == [
        *("bond", "yield", "t", "bill", "currency", "of", "the", "uss")
    ]
    assert loadable.matches("popcorn sales", ("corn",)) == 0
    assert loadable.matches("curves of the yield", ("yield curve",)) == 0


def test_both_searches_of_connected_apps_name_the_pipeline(control_db, installed, monkeypatch):
    from openlakehouse.routers import mcp
    from openlakehouse.security import Principal

    monkeypatch.setattr(mcp.catalog_routes, "search", lambda p, env, q: [])
    monkeypatch.setattr(mcp.catalog_routes, "semantic_search", lambda p, env, q, limit: [])
    viewer = Principal("1", "v", "viewer")
    for tool, key in (("search_catalog", "hits"), ("find_tables", "tables")):
        out = mcp.call_tool(viewer, {"name": tool, "arguments": {"query": "yield curve"}})["structuredContent"]
        assert out[key] == [] and [x["pipeline"] for x in out["not_loaded_yet"]] == ["yields_medallion"]
        assert mcp.call_tool(viewer, {"name": tool, "arguments": {"query": "orders"}})["structuredContent"] == {key: []}

    def down(ident: str) -> bool:
        raise ConnectionError("no catalog")

    monkeypatch.setattr(loadable, "_exists", down)  # a search still answers
    out = mcp.call_tool(viewer, {"name": "search_catalog", "arguments": {"query": "yield curve"}})
    assert out["structuredContent"] == {"hits": []}
