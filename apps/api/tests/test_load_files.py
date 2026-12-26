"""Loading uploaded files with the assistant (ADR-0102)."""

from __future__ import annotations

import pytest
from openlakehouse import load_files
from openlakehouse.security import Principal

PATHS = [
    "landing/sales/a.csv",
    "landing/sales/b.csv",
    "landing/mixed/one.csv",
    "landing/mixed/two.pdf",
    "landing/docs/terms.pdf",
    "landing/docs/faq.md",
    "landing/2026 plan/x.exe",
    "landing/top.json",
]
FILES = [{"path": p, "size": 10, "modified": f"2026-12-{i + 1:02}"} for i, p in enumerate(PATHS)]
P = Principal("1", "u", "engineer")


@pytest.fixture
def check(monkeypatch):
    from openlakehouse import actions, drafts, llm

    seen: list = []

    def tool(p, name, args):
        if name == "list_files":
            return load_files.listed(FILES, limit=args["limit"])
        if (args["namespace"], args["table"]) == ("brz_files", "sales"):
            return {"schema": []}
        raise ValueError("Table not found")

    monkeypatch.setattr(drafts, "_tool", tool)
    monkeypatch.setattr(drafts, "free_schedule_name", lambda name: name)
    monkeypatch.setattr(actions, "check_params", lambda pipeline, params: seen.append((pipeline, params)))
    monkeypatch.setattr(llm, "embedding_configured", lambda: True)

    def run(path, **more):
        (out,) = load_files.check(P, {"path": path, **more})
        assert seen[-1] == ("ingest_file", out["params"]) and out["pipeline"] == "ingest_file"
        return out

    return run


def test_the_listing_is_newest_first_and_leaves_out_what_cannot_be_loaded():
    out = load_files.listed(FILES, limit=2)
    assert out["total"] == 7 and [f["path"] for f in out["files"]] == ["landing/top.json", "landing/docs/faq.md"]
    assert [f["format"] for f in out["files"]] == ["json", "document"]
    assert [f["path"] for f in load_files.listed(FILES, "TERMS")["files"]] == ["landing/docs/terms.pdf"]


@pytest.mark.parametrize("path", ["landing/sales/a.csv", "sales/a.csv", "/landing/sales/a.csv", "a.csv", "A.CSV"])
def test_one_file_can_be_named_in_several_ways(check, path):
    out = check(path)
    target = {"target_namespace": "brz_files", "target_table": "a", "mode": "append"}
    assert out["params"] == {"source": "landing/sales/a.csv", **target}
    assert out["reason"] == "Load 1 file (a.csv) into a new table brz_files.a."


@pytest.mark.parametrize("path", ["landing/sales", "sales/", "landing/sales/*", "landing/sales/*.csv"])
def test_a_folder_or_pattern_loads_all_its_files(check, path):
    out = check(path)
    assert out["params"]["source"] == "landing/sales/*.csv" and out["params"]["target_table"] == "sales"
    assert "2 files (a.csv, b.csv)" in out["reason"] and "added to its rows" in out["reason"]
    assert "in place of its rows" in check(path, mode="replace")["reason"]


def test_files_that_come_later_get_a_file_trigger(check, monkeypatch):
    from types import SimpleNamespace

    from openlakehouse.routers import orchestration
    from openlakehouse_connectors.pipelines import ingest_file

    monkeypatch.setattr(orchestration, "runner", lambda: SimpleNamespace(pipelines={"ingest_file": ingest_file}))

    def propose(path, **more):
        return load_files.check(P, {"path": path, "new_files_too": True, **more})

    run, schedule = propose("landing/sales")
    assert (run["kind"], run["params"]["source"]) == ("pipeline_run", "landing/sales/*.csv")
    assert (schedule["kind"], schedule["watch_path"]) == ("schedule", "landing/sales/*.csv")
    assert "source" not in schedule["params"] and schedule["params"]["target_table"] == "sales"
    assert schedule["name"] == "Load sales" and schedule["cron"] == ""
    assert propose("landing/sales/a.csv")[1]["watch_path"] == "landing/sales/*.csv"  # the like of the file named
    assert propose("landing/docs")[1]["watch_path"] == "landing/docs/*"
    (only,) = propose("landing/stores/*.csv")  # nothing there yet
    assert only["watch_path"] == "landing/stores/*.csv" and only["params"]["target_table"] == "stores"
    for path, message in (("landing/stores", "no file matches"), ("landing/top.json", "watch_path must be")):
        with pytest.raises(ValueError, match=message):
            propose(path)


def test_documents_become_searchable_passages(check, monkeypatch):
    from openlakehouse import llm

    out = check("docs")["params"]
    assert (out["source"], out["format"], out["searchable"]) == ("landing/docs/*", "document", True)
    assert (out["target_namespace"], out["target_table"]) == ("brz_docs", "passages")
    monkeypatch.setattr(llm, "embedding_configured", lambda: False)
    assert "searchable" not in check("docs")["params"]


def test_the_model_is_told_what_to_fix(check):
    for path, more, message in (
        ("", {}, "path is missing"),
        ("nope.csv", {}, "no file matches"),
        ("landing/mixed", {}, r"one format at a time: landing/mixed/\*.csv, landing/mixed/\*.pdf"),
        ("a.csv", {"table": "gld_sales.a"}, "starts with brz_"),
        ("a.csv", {"mode": "merge"}, "mode must be"),
    ):
        with pytest.raises(ValueError, match=message):
            check(path, **more)
    assert check("a.csv", table="lakehouse.brz_shop.orders")["params"]["target_namespace"] == "brz_shop"
    assert check("a.csv", table="orders")["params"]["target_table"] == "orders"


def test_names_are_made_from_the_file():
    def name(*files):
        source = files[0] if len(files) == 1 else "landing/north/*.csv"
        return load_files._target("", source, list(files), "csv")[1]

    assert name("landing/x/2026 Orders-EU.csv") == "t_2026_orders_eu"
    assert name("landing/north/orders-2025.csv", "landing/north/orders-2026.csv") == "orders"
    assert name("landing/north/a.csv", "landing/north/b.csv") == "north"


def test_only_engineers_are_offered_it_and_only_when_they_speak_of_files(control_db):
    from openlakehouse import agent

    def offered(role, text):
        names = {t["function"]["name"] for t in agent.tool_specs(Principal("1", "u", role), text)}
        assert ("list_files" in names) is ("propose_load_files" in names)
        return "list_files" in names

    for text in ("Load terms.pdf", "import the stores", "the files I uploaded", "this document", "a CSV"):
        assert offered("engineer", text), text
        assert not offered("analyst", text), text
    assert not offered("engineer", "How many orders?") and not offered("engineer", "Document the orders table")


def test_listing_files_over_mcp_needs_an_engineer(control_db, monkeypatch):
    from openlakehouse.routers import files, mcp

    monkeypatch.setattr(files, "list_landing", lambda p, folder="": FILES)
    out = mcp.call_tool(P, {"name": "list_files", "arguments": {"contains": "docs/", "limit": 1}})
    assert out["structuredContent"]["total"] == 2 and len(out["structuredContent"]["files"]) == 1
    denied = mcp.call_tool(Principal("2", "a", "analyst"), {"name": "list_files", "arguments": {}})
    assert denied["isError"] and "engineer" in denied["content"][0]["text"]


def test_a_model_that_repeats_itself_makes_one_proposal(monkeypatch):
    from openlakehouse import agent

    run, schedule = {"kind": "pipeline_run", "pipeline": "ingest_file"}, {"kind": "schedule", "name": "Load a"}
    monkeypatch.setattr(load_files, "check", lambda p, a: [run, schedule] if a.get("new_files_too") else [run])
    turn = agent.Turn()
    for args in ({}, {}, {"new_files_too": True}):
        assert agent._propose(P, "propose_load_files", args, turn).startswith("Proposed")
    assert turn.proposals == [run, schedule]
