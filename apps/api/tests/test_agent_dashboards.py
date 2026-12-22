"""Agent-drafted dashboards (ADR-0059): analysts get propose_dashboard; every widget query is checked by running it
as the caller; row values never reach the model; the user creates the dashboard with the regular route."""

from __future__ import annotations

from test_agent import call, env  # noqa: F401 — the agent test fixture

SQL = "SELECT count(*) AS n FROM lakehouse.gld_sales.fct_orders"  # the fake engine returns one column, n


def _w(**kw):
    return {"title": "Orders", "sql": SQL, "chart": "kpi", "y": ["n"], **kw}


def _tool_texts(env):  # noqa: F811
    return [m["content"] for m in env["local"].requests[-1]["messages"] if m["role"] == "tool"]


def test_viewers_do_not_get_the_tool(env):  # noqa: F811
    env["local"].script = [call("propose_dashboard", {"name": "x", "widgets": [_w()]}), {"content": "no"}]
    out = env["turn"]("viewer", "draft a dashboard").json()
    names = {t["function"]["name"] for t in env["local"].requests[0]["tools"]}
    assert "propose_dashboard" not in names
    assert out["proposals"] == [] and out["steps"][0]["ok"] is False and env["sql"] == []


def test_bad_drafts_go_back_to_the_model(env):  # noqa: F811
    bad = [
        ({"name": "", "widgets": [_w()]}, "name is required"),
        ({"name": "D", "widgets": []}, "1 to 6 widgets"),
        ({"name": "D", "widgets": [_w()] * 7}, "1 to 6 widgets"),
        ({"name": "D", "widgets": ["x"]}, "a widget is an object"),
        ({"name": "D", "widgets": [_w(sql="DROP TABLE lakehouse.gld_sales.fct_orders")]}, "read-only"),
        ({"name": "D", "widgets": [_w(sql="SELECT $day AS n")]}, "Unknown dashboard parameters"),
        ({"name": "D", "widgets": [_w(chart="pie")]}, "Input should be"),
        ({"name": "D", "widgets": [_w(chart="bar")]}, "needs an x field"),
        ({"name": "D", "widgets": [_w(), _w(y=["revenue"])]}, "widget 2: chart fields ['revenue']"),
    ]
    # One turn each: the agent has a limited number of steps per turn.
    for args, msg in bad:
        env["local"].script = [call("propose_dashboard", args), {"content": "sorry"}]
        out = env["turn"]("analyst", "Draft a dashboard").json()
        assert out["proposals"] == [] and out["steps"][0]["ok"] is False, args
        assert msg in _tool_texts(env)[0], _tool_texts(env)[0]
    assert all("DROP" not in s[0] for s in env["sql"])


def test_a_good_draft_is_proposed_and_the_user_creates_it(env):  # noqa: F811
    widgets = [_w(title="Trend", chart="bar", x="n"), _w(title=" All  orders ", sql=SQL + ";"), _w(chart="table", y=[])]
    env["local"].script = [
        call("propose_dashboard", {"name": "Sales", "description": " Orders  overview", "widgets": widgets}),
        {"content": "I drafted Sales."},
    ]
    out = env["turn"]("analyst", "Draft a sales dashboard").json()
    (p,) = out["proposals"]
    assert (p["kind"], p["name"], p["description"]) == ("dashboard", "Sales", "Orders overview")
    assert [(w["title"], w["sql"], w["position"]) for w in p["widgets"]] == [
        ("All orders", SQL, {"x": 0, "y": 0, "w": 3, "h": 2}),
        ("Trend", SQL, {"x": 0, "y": 2, "w": 6, "h": 4}),
        ("Orders", SQL, {"x": 6, "y": 2, "w": 6, "h": 4}),
    ]
    assert env["sql"] == [(SQL, "read", "analyst")] * 3  # checked as the user, read-only
    assert "42" not in _tool_texts(env)[0]
    assert env["req"]("GET", "/dashboards", "analyst").json() == []  # nothing created yet
    body = {k: p[k] for k in ("name", "description", "widgets")}
    assert env["req"]("POST", "/dashboards", "viewer", json=body).status_code == 403
    r = env["req"]("POST", "/dashboards", "analyst", json=body)
    assert r.status_code == 201, r.text
    assert r.json()["widget_count"] == 3
