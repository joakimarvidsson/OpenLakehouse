"""Agent-drafted notebooks (ADR-0091): engineers get propose_notebook; the model gives text, queries and charts, never
Python; the queries are checked as the caller; the user creates the notebook with the regular route."""

from __future__ import annotations

import runpy

import pandas as pd
import pytest
from openlakehouse import notebook_draft as nd
from test_agent import call, env  # noqa: F401 - the agent test fixture

SQL = "SELECT count(*) AS n FROM lakehouse.gld_sales.fct_orders"  # the fake engine returns one column, n


def _s(**kw):
    return {"title": "Orders", "text": "How many orders there are.", "sql": SQL, "chart": "kpi", "y": ["n"], **kw}


@pytest.fixture
def sales(env, monkeypatch):  # noqa: F811
    """A project with one notebook."""
    assert env["req"]("POST", "/projects", "engineer", json={"name": "sales"}).status_code == 201
    monkeypatch.setattr(nd, "_names", lambda project: {"old-one"})
    return env


def _draft(env, role="engineer", **args):  # noqa: F811
    env["local"].script = [
        call("propose_notebook", {"project": "sales", "title": "New orders", **args}),
        {"content": "ok"},
    ]
    out = env["turn"](role, "Draft a notebook about orders").json()
    return out, [m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"][0]


def test_only_engineers_get_the_tool(sales):
    out, _ = _draft(sales, "analyst", steps=[_s()])
    names = {t["function"]["name"] for t in sales["local"].requests[0]["tools"]}
    assert "propose_notebook" not in names and out["proposals"] == [] and sales["sql"] == []


def test_bad_drafts_go_back_to_the_model(sales):
    for args, msg in (
        ({"project": "nope", "steps": [_s()]}, "unknown project 'nope'"),
        ({"title": "Old one!", "steps": [_s()]}, "'old-one' already exists"),
        ({"title": "?", "steps": [_s()]}, "title is required"),
        ({"steps": []}, "1 to 8 steps"),
        ({"steps": [_s(), _s(sql="DROP TABLE x")]}, "step 2: "),
        ({"steps": [_s(y=["revenue"])]}, "chart fields ['revenue']"),
    ):
        out, text = _draft(sales, **args)
        assert out["proposals"] == [] and msg in text, text
    assert all("DROP" not in s[0] for s in sales["sql"])


def test_without_a_notebook_server_the_model_is_told(env):  # noqa: F811
    env["req"]("POST", "/projects", "engineer", json={"name": "sales"})
    out, text = _draft(env, steps=[_s()])
    assert out["proposals"] == [] and "Notebooks are not configured" in text


def test_a_good_draft_is_only_proposed(sales):
    out, text = _draft(sales, steps=[_s(), _s(title="All", chart="table", y=[])])
    (p,) = out["proposals"]
    assert (p["kind"], p["project"], p["name"], p["title"]) == ("notebook", "sales", "new-orders", "New orders")
    assert [s["title"] for s in p["steps"]] == ["Orders", "All"] and SQL in p["source"]
    assert "42" not in text and "only if the user confirms" in text
    assert sales["sql"] == [(SQL, "read", "engineer")] * 2


ROWS = pd.DataFrame({"day": ["2026-01-01", "2026-01-02"], "year": [2025, 2026], "a.b": [1.0, 2.0], "c": [3, 4]})
TYPES = {"day": "DATE", "year": "BIGINT", "a.b": "DOUBLE", "c": "BIGINT"}


def _step(kind, x=None, y=(), **kw):
    chart = {"type": kind, "x": x, "y": list(y)}
    return {"title": f"A {kind}", "text": "", "sql": "SELECT 1", "chart": chart, "types": TYPES, **kw}


def test_the_code_runs_and_keeps_text_as_text(monkeypatch, tmp_path):
    """The generated notebook is run by marimo itself, with awkward text in every place that takes text."""
    from openlakehouse_sdk import notebook as sdk

    asked = []

    class Result:
        def to_pandas(self):
            return ROWS

    class Fake:
        def sql(self, query, limit):
            asked.append((" ".join(query.split()), limit))
            return Result()

    monkeypatch.setattr(sdk, "connect", Fake)
    odd = 'It\'s """quoted""" \\ {x}\n<img src=x> ![i](http://x.example/)'
    steps = [
        _step("kpi", y=["c"], title=odd, text=odd),
        _step("table", title=odd),
        _step("line", "day", ["a.b"], title=odd),
        _step("area", "day", ["a.b", "c"]),
        _step("bar", "year", ["c"], sql="SELECT 'a\"\"\"' AS x,\n  '\\' AS y"),
        _step("scatter", "a.b", ["c"], sql="SELECT 1\nFROM t"),
    ]
    code = nd.source(odd, steps)
    assert "SELECT 1\n        FROM t" in code
    (tmp_path / "draft.py").write_text(code)
    outputs, defs = runpy.run_path(str(tmp_path / "draft.py"), run_name="draft")["app"].run()
    assert [k for k in defs if k.startswith("step_")] and len(asked) == 6
    assert asked[4] == ("SELECT 'a\"\"\"' AS x, '\\' AS y", nd.ROWS)
    shown = [o for o in outputs if o is not None]
    html = "".join(o.text for o in shown if hasattr(o, "text"))
    assert len(shown) == 1 + 2 * len(steps) and "<img" not in html
    specs = [o._spec for o in shown if hasattr(o, "_spec")]
    fields = [(s["encoding"]["x"]["field"], s["encoding"]["x"]["type"], s["encoding"]["y"]["field"]) for s in specs]
    assert fields == [
        ("day", "temporal", "a\\.b"),
        ("day", "temporal", "value"),
        ("year", "ordinal", "c"),
        ("a\\.b", "quantitative", "c"),
    ]
