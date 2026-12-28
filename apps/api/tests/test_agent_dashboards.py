"""Agent-drafted dashboards (ADR-0059): analysts get propose_dashboard; every widget query is checked by running it
as the caller; row values never reach the model; the user creates the dashboard with the regular route."""

from __future__ import annotations

import pytest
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


def test_a_draft_that_is_drafted_again_replaces_the_one_before(env):  # noqa: F811 — ADR-0246
    """MiniCPM5 proposed the same dashboard three times in one turn, and the user got three cards."""
    env["local"].script = [
        call("propose_dashboard", {"name": "Sales", "widgets": [_w(title="First")]}),
        call("propose_dashboard", {"name": "Costs", "widgets": [_w()]}),
        call("propose_dashboard", {"name": "sales ", "widgets": [_w(title="Second")]}),
        {"content": "I drafted them."},
    ]
    out = env["turn"]("analyst", "Draft a sales and a costs dashboard").json()
    assert [(p["name"], p["widgets"][0]["title"]) for p in out["proposals"]] == [
        ("Costs", "Orders"),
        ("sales", "Second"),
    ]


def _board(env, role="analyst"):  # noqa: F811
    chart = {"type": "bar", "x": "n", "y": ["n"], "aggregation": "sum", "stacked": True}
    body = {"name": "Sales", "widgets": [{"title": "Orders", "sql": SQL, "chart": chart}]}
    r = env["req"]("POST", "/dashboards", role, json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _widget(env, role="analyst", **args):  # noqa: F811
    env["local"].script = [call("propose_dashboard_widget", args), {"content": "done"}]
    out = env["turn"](role, "Change the dashboard").json()
    return out["proposals"], _tool_texts(env)[0]


def test_a_widget_is_added_only_when_the_user_applies_it(env):  # noqa: F811
    d = _board(env)
    (p,), text = _widget(env, dashboard_id=d["id"], title="Total", sql=SQL, chart="kpi", y=["n"])
    assert "42" not in text
    assert (p["kind"], p["dashboard"], p["widget_id"], p["base"]) == ("widget", "Sales", None, None)
    assert p["position"] == {"x": 0, "y": 4, "w": 3, "h": 2}  # below the existing widget
    path = f"/dashboards/{d['id']}"
    assert env["req"]("GET", path, "analyst").json()["widget_count"] == 1
    body = {k: p[k] for k in ("title", "sql", "chart", "position")}
    assert env["req"]("POST", f"{path}/widgets", "analyst", json=body).status_code == 201


def test_a_widget_change_keeps_the_rest_and_never_overwrites_a_newer_one(env):  # noqa: F811
    d = _board(env)
    wid = d["widgets"][0]["id"]
    (p,), _ = _widget(env, dashboard_id=d["id"], widget_id=wid, chart="line")
    assert (p["title"], p["sql"], p["base"]["chart"]["type"]) == ("Orders", SQL, "bar")
    c = p["chart"]
    assert (c["type"], c["x"], c["y"], c["aggregation"], c["stacked"]) == ("line", "n", ["n"], "sum", True)
    path = f"/dashboards/{d['id']}/widgets/{wid}"
    body = {**{k: p[k] for k in ("title", "sql", "chart")}, "expected_updated_at": p["base"]["updated_at"]}
    r = env["req"]("PATCH", path, "analyst", json=body)
    assert r.status_code == 200 and r.json()["widgets"][0]["chart"]["type"] == "line", r.text
    assert env["req"]("PATCH", path, "analyst", json=body).status_code == 409  # it changed since the draft


def test_widget_drafts_are_checked(env):  # noqa: F811
    d = _board(env, "engineer")
    wid = d["widgets"][0]["id"]
    for role, args, msg in (
        ("analyst", {"dashboard_id": d["id"], "title": "T", "sql": SQL, "chart": "table"}, "may not change"),
        ("engineer", {"dashboard_id": "nope"}, "not found"),
        ("engineer", {"dashboard_id": d["id"], "widget_id": "nope"}, "no widget"),
        ("engineer", {"dashboard_id": d["id"], "widget_id": wid}, "nothing would change"),
        ("engineer", {"dashboard_id": d["id"], "widget_id": wid, "y": ["m"]}, "not columns"),
        ("engineer", {"dashboard_id": d["id"], "title": "T"}, "title and sql are required"),
        ("engineer", {"dashboard_id": d["id"], "widget_id": wid, "sql": "DROP TABLE x"}, "read-only"),
    ):
        proposals, text = _widget(env, role, **args)
        assert proposals == [] and text.startswith("Error") and msg in text, text


def test_a_draft_that_keeps_nothing_of_a_widget_is_added_beside_it(env):  # ADR-0081  # noqa: F811
    d = _board(env)
    (p,), text = _widget(
        env, dashboard_id=d["id"], widget_id=d["widgets"][0]["id"], title="T", sql=SQL + " LIMIT 1", chart="kpi"
    )
    assert p["widget_id"] is None and p["base"] is None and "the old one stays" in text
    assert p["chart"]["type"] == "kpi" and p["chart"]["y"] == ["n"]  # filled in: the only column


@pytest.mark.parametrize(
    ("chart", "x", "y", "types", "expected"),
    [
        ("kpi", None, [], {"n": "BIGINT"}, (None, ["n"])),
        ("kpi", None, [], {"a": "BIGINT", "b": "BIGINT"}, (None, [])),
        ("bar", None, [], {"customer": "VARCHAR", "total": "DOUBLE"}, ("customer", ["total"])),
        ("bar", None, ["total"], {"customer": "VARCHAR", "total": "DECIMAL(38,2)"}, ("customer", ["total"])),
        ("bar", "customer", ["revenue"], {"customer": "VARCHAR", "total": "DOUBLE"}, ("customer", ["revenue"])),
        ("bar", None, [], {"year": "INTEGER", "total": "DOUBLE"}, (None, [])),
        ("map", None, [], {"country": "VARCHAR", "total": "DOUBLE"}, ("country", ["total"])),
        ("scatter", None, [], {"a": "VARCHAR", "b": "DOUBLE"}, (None, [])),
    ],
)
def test_chart_fields_are_filled_in_only_when_there_is_one_reading(chart, x, y, types, expected):  # ADR-0079
    from openlakehouse.drafts import _chart_fields

    assert _chart_fields(chart, x, y, [{"name": k, "type": v} for k, v in types.items()]) == expected


@pytest.mark.parametrize(
    ("column", "chart", "places"),
    [
        ("state_code", "map", "us_states"),
        ("State", "map", "us_states"),
        ("county_code", "map", "us_counties"),
        ("country", "map", "countries"),
        ("statement", "map", "countries"),
        ("state_code", "bar", None),
    ],
)
def test_a_map_is_of_the_places_that_its_column_names(monkeypatch, column, chart, places):  # ADR-0142
    from openlakehouse import drafts

    columns = [{"name": column, "type": "VARCHAR"}, {"name": "n", "type": "BIGINT"}]
    monkeypatch.setattr(drafts, "_tool", lambda p, name, args: {"columns": columns})
    w = drafts._widget(None, {"title": "T", "sql": SQL, "chart": chart, "x": column, "y": ["n"]})
    assert w["chart"]["places"] == places


def test_a_drafted_map_with_coordinates_shows_points():  # ADR-0145
    from openlakehouse.drafts import _places

    assert _places("state_code", ["state_code", "Latitude", "longitude", "n"]) == "points"
    assert _places("city", ["city", "latitude", "n"]) == "countries"


def test_saved_query_widgets_are_left_to_the_user(env):  # noqa: F811
    from openlakehouse.db import DashboardWidget, SavedQuery, session_scope

    d = _board(env)
    with session_scope() as db:
        q = SavedQuery(name="Orders", sql=SQL, created_by="analyst")
        db.add(q)
        db.flush()
        w = db.query(DashboardWidget).one()
        w.sql, w.saved_query_id = None, q.id
        db.commit()
    proposals, text = _widget(env, dashboard_id=d["id"], widget_id=d["widgets"][0]["id"], chart="line")
    assert proposals == [] and "saved query" in text
