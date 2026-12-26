"""Coding agents work on a whole project as files (ADR-0090): they read it and request changes, a person approves."""

from __future__ import annotations

import json

import pytest
from openlakehouse import project_changes as pc
from test_actions import _model, connect, engine, env, names, tool  # noqa: F401 - fixtures
from test_oauth import auth

SQL = "SELECT symbol, close_usd FROM lakehouse.slv_markets.prices\n"
TOP = "SELECT symbol, max(close_usd) AS top FROM {{ ref('daily_close') }} GROUP BY symbol\n"
BOARD = {
    "name": "Prices",
    "widgets": [{"title": "Top", "chart": {"type": "table"}, "sql": "top.sql"}],
}


@pytest.fixture
def notebooks(monkeypatch):
    """A notebook server that keeps its files in a dict."""
    from openlakehouse.config import get_settings
    from openlakehouse.routers import project_files as routes

    monkeypatch.setenv("OLH_NOTEBOOKS_AGENT_URL", "http://agent")
    get_settings.cache_clear()
    kept = {"daily": "import marimo\n"}

    class Agent:
        def request(self, method, path, json=None):
            name = path.split("/")[3:]
            if method == "GET":
                return {"source": kept[name[0]], "modified": 0.0} if name else [{"name": n} for n in kept]
            kept[name[0]] = json["source"]

    monkeypatch.setattr(routes, "AgentClient", Agent)
    return kept


def read(env, tok, **args):  # noqa: F811
    return tool(env, tok, "get_project_files", project="markets", **args)["result"]


def ask(env, tok, files, **args):  # noqa: F811
    return tool(env, tok, "request_project_changes", project="markets", files=files, reason="x", **args)["result"]


def ok(res):
    assert not res["isError"], res["content"][0]["text"]
    return res["structuredContent"]


def approve(env, req):  # noqa: F811
    return env["client"].post(f"/api/actions/{req['id']}/approve", headers=auth(env)).json()


def test_a_project_is_read_as_files_in_parts(env, monkeypatch):  # noqa: F811
    _model([{"type": "not_null", "column": "symbol"}], "mdl_markets")
    tok = connect(env, scope="mcp")
    got = ok(read(env, tok))
    assert list(got["files"]) == ["openlakehouse.json", "models/daily_close.sql", "models/daily_close.json"]
    assert got["files"]["models/daily_close.sql"] == SQL and got["omitted"] == []
    assert list(ok(read(env, tok, paths=["models/"]))["files"]) == list(got["files"])[1:]
    monkeypatch.setattr(pc, "ANSWER_CHARS", 10)
    part = ok(read(env, tok, paths=["models/daily_close.json", "models/daily_close.sql"]))
    assert list(part["files"]) == ["models/daily_close.sql"] and part["omitted"] == ["models/daily_close.json"]
    for paths, msg in ((["model"], "not in the project"), (["/"], "list of file"), ([1], "list of file")):
        r = read(env, tok, paths=paths)
        assert r["isError"] and msg in r["content"][0]["text"], r
    assert tool(env, tok, "get_project_files", project="nope")["result"]["isError"]


def test_viewers_and_the_assistant_do_not_get_the_file_tools(env):  # noqa: F811
    from openlakehouse.agent import tool_specs
    from openlakehouse.security import Principal

    _model([{"type": "not_null", "column": "symbol"}], "mdl_markets")
    vic = connect(env, "vic")
    assert not {"get_project_files", "request_project_changes"} & names(env, vic)
    assert read(env, vic)["isError"]
    assert "get_project_files" not in {t["function"]["name"] for t in tool_specs(Principal("", "", "admin"))}


def test_a_set_of_changes_is_saved_together_after_approval(env, engine, notebooks):  # noqa: F811
    _model([{"type": "not_null", "column": "symbol"}], "mdl_markets")
    tok = connect(env)
    now = ok(read(env, tok))["files"]
    files = {
        "models/daily_close.sql": now["models/daily_close.sql"],  # not changed: left out of the request
        "models/top_close.sql": TOP,
        "notebooks/daily.py": "import marimo as mo\n",
        "dashboards/prices/dashboard.json": json.dumps(BOARD),
        "dashboards/prices/top.sql": "SELECT * FROM lakehouse.mdl_markets.top_close\n",
    }
    req = ok(ask(env, tok, files))
    assert req["status"] == "pending" and req["payload"]["files"] == sorted(set(files) - {"models/daily_close.sql"})
    assert "base" not in req["payload"]  # the agent has the text
    assert ok(read(env, tok))["files"] == now and notebooks == {"daily": "import marimo\n"}

    (shown,) = env["client"].get("/api/actions?status=pending", headers=auth(env)).json()
    assert shown["payload"]["files"]["models/top_close.sql"] == TOP
    assert shown["payload"]["base"]["notebooks/daily.py"] == "import marimo\n"
    assert shown["payload"]["base"]["models/top_close.sql"] is None
    assert {(c["kind"], c["name"], c["action"]) for c in shown["payload"]["changes"]} == {
        ("model", "top_close", "create"),
        ("dashboard", "Prices", "create"),
        ("notebook", "daily", "update"),
    }
    done = approve(env, req)
    assert done["status"] == "approved" and done["result"] == {
        "project": "markets",
        "changed": 3,
        "models": ["top_close"],
    }, done
    told = tool(env, tok, "get_request", request_id=req["id"])["result"]["structuredContent"]["next"]
    assert (told["pipeline"], told["params"]) == ("sql_models", {"project": "markets", "select": "+top_close"})
    after = ok(read(env, tok))["files"]
    assert after["models/top_close.sql"] == TOP and "dashboards/prices/dashboard.json" in after
    assert notebooks == {"daily": "import marimo as mo\n"}


def test_changes_are_checked_when_requested(env, engine):  # noqa: F811
    _model([{"type": "not_null", "column": "symbol"}], "mdl_markets")
    tok = connect(env)
    for files, msg in (
        ({"models/daily_close.sql": SQL}, "nothing would change"),
        ({"models/x.sql": "DROP TABLE x"}, "SELECT"),
        ({"models/x.sql": "SELECT * FROM {{ ref('nope') }}"}, "unknown model"),
        ({"models/x.sql": "SELECT close_eur FROM lakehouse.gld_markets.daily_close"}, "models/x: "),
        ({"models/daily_close.json": '{"testz": []}'}, "unknown keys testz"),
        ({"dashboards/x/dashboard.json": json.dumps(BOARD)}, "top.sql"),
        ({"src/main.py": "print()"}, "src/main.py would not be used"),
        ({"openlakehouse.json": "{}"}, "cannot be changed"),
        ({f"models/{n}.sql": "SELECT 1 AS n -- " + "x" * 600_000 for n in "xy"}, "at most 100 files"),
    ):
        r = ask(env, tok, files)
        assert r["isError"] and msg in r["content"][0]["text"], (list(files), r)
    assert env["client"].get("/api/actions", headers=auth(env)).json() == []


def test_the_request_says_what_it_breaks_outside_of_it(env, engine):  # noqa: F811
    _model([{"type": "not_null", "column": "symbol"}], "mdl_markets")
    tok = connect(env)
    c = env["client"]
    top = {"name": "top_close", "sql": TOP}
    assert c.post("/api/projects/markets/models", json=top, headers=auth(env)).status_code == 201
    fewer = {"models/daily_close.sql": "SELECT symbol FROM lakehouse.slv_markets.prices"}
    adapted = {**fewer, "models/top_close.sql": "SELECT symbol FROM {{ ref('daily_close') }}"}
    for files, users in ((fewer, ["top_close"]), (adapted, [])):
        req = ok(ask(env, tok, files))
        broken = {b["model"]: b for b in req["payload"]["breaks"]}
        assert broken["daily_close"]["removed_columns"] == ["close_usd"], req
        assert [u["name"] for u in broken["daily_close"]["used_by"]] == users


def test_only_a_change_to_the_same_files_stops_a_request(env, engine):  # noqa: F811
    _model([{"type": "not_null", "column": "symbol"}], "mdl_markets")
    tok = connect(env)
    edit = SQL.replace("prices", "prices_v2")
    first, same, other = (
        ok(ask(env, tok, f))
        for f in (
            {"models/daily_close.sql": edit},
            {"models/daily_close.sql": SQL.replace("prices", "prices_v3")},
            {"models/top_close.sql": TOP},
        )
    )
    assert approve(env, first)["status"] == "approved"
    late = approve(env, same)
    assert late["status"] == "failed" and "models/daily_close.sql was changed since" in late["result"]["error"]
    assert approve(env, other)["status"] == "approved"
    files = ok(read(env, tok))["files"]
    assert files["models/daily_close.sql"] == edit and files["models/top_close.sql"] == TOP
    kept = env["client"].get("/api/projects/markets/models/daily_close/versions", headers=auth(env)).json()
    assert len(kept) == 1  # and can be undone (ADR-0084)
