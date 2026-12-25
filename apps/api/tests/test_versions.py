"""Earlier versions of SQL models and dashboards, and going back to them (ADR-0084)."""

from __future__ import annotations

import pytest
from openlakehouse.security import Principal
from test_dashboards import client, lake  # noqa: F401 — the dashboard test fixtures

SQL = "SELECT symbol, close FROM lakehouse.gld_markets.fct_daily_features"
M = "/api/projects/lab/models"


@pytest.fixture
def api(client, control_db):  # noqa: F811
    with control_db.session_scope() as db:
        db.add(control_db.Project(id="p1", name="lab", created_by="eng"))
        db.commit()
    client.as_("eng", "engineer")
    return client, client.as_


def ok(r, status=200):
    assert r.status_code == status, r.text
    return r.json() if r.content else None


def test_a_model_goes_back_and_forth(api):
    c, as_ = api
    ok(c.post(M, json={"name": "a", "sql": SQL, "tests": [{"type": "min_rows", "min_rows": 1}]}), 201)
    assert ok(c.get(f"{M}/a/versions")) == []
    ok(c.put(f"{M}/a", json={"sql": SQL}))  # changes nothing
    assert ok(c.get(f"{M}/a/versions")) == []
    as_("eng2", "engineer")
    ok(c.put(f"{M}/a", json={"sql": f"{SQL} LIMIT 1", "tests": []}))
    ok(c.put(f"{M}/a", json={"description": "one row"}))
    two, one = ok(c.get(f"{M}/a/versions"))
    assert (one["changes"], two["changes"]) == (["sql", "tests"], ["description"])
    assert (one["written_by"], one["changed_by"], two["written_by"]) == ("eng", "eng2", "eng2")
    assert one["content"]["sql"] == SQL and one["content"]["tests"]

    back = ok(c.post(f"{M}/a/versions/{one['id']}/restore"))
    assert (back["sql"], back["description"], len(back["tests"])) == (SQL, "", 1)
    versions = ok(c.get(f"{M}/a/versions"))
    assert [v["action"] for v in versions] == ["restore", "update", "update"]
    assert c.post(f"{M}/a/versions/{one['id']}/restore").status_code == 409  # it is already this
    undone = ok(c.post(f"{M}/a/versions/{versions[0]['id']}/restore"))  # undo the undo
    assert (undone["sql"], undone["description"], undone["tests"]) == (f"{SQL} LIMIT 1", "one row", [])


def test_a_deleted_model_comes_back_when_its_project_still_compiles(api):
    c, _ = api
    ok(c.post(M, json={"name": "a", "sql": SQL}), 201)
    ok(c.post(M, json={"name": "b", "sql": "SELECT * FROM {{ ref('a') }}"}), 201)
    ok(c.delete(f"{M}/b"), 204)
    ok(c.delete(f"{M}/a"), 204)
    gone = {x["name"]: x for x in ok(c.get("/api/projects/lab/deleted-models"))}
    assert set(gone) == {"a", "b"} and gone["a"]["deleted_by"] == "eng"
    assert ok(c.get(f"{M}/b/versions"))[0]["changes"] == ["deleted"]
    r = c.post(f"{M}/b/versions/{gone['b']['version_id']}/restore")
    assert r.status_code == 422 and "unknown model" in r.text  # it reads a
    ok(c.post(f"{M}/a/versions/{gone['a']['version_id']}/restore"))
    ok(c.post(f"{M}/b/versions/{gone['b']['version_id']}/restore"))
    assert [m["name"] for m in ok(c.get(M))] == ["a", "b"]
    assert ok(c.get("/api/projects/lab/deleted-models")) == []


def test_only_engineers_see_and_restore_model_versions(api):
    c, as_ = api
    ok(c.post(M, json={"name": "a", "sql": SQL}), 201)
    ok(c.put(f"{M}/a", json={"sql": f"{SQL} LIMIT 1"}))
    (v,) = ok(c.get(f"{M}/a/versions"))
    ok(c.post(M, json={"name": "b", "sql": SQL}), 201)
    assert c.post(f"{M}/b/versions/{v['id']}/restore").status_code == 404  # a version of another model
    assert c.get(f"{M}/nope/versions").status_code == 404
    as_("ana", "analyst")
    assert c.get(f"{M}/a/versions").status_code == 403
    assert c.post(f"{M}/a/versions/{v['id']}/restore").status_code == 403
    assert c.get("/api/projects/lab/deleted-models").status_code == 403


def test_versions_are_limited_and_go_with_the_project(api, control_db, monkeypatch):
    from openlakehouse import versions

    monkeypatch.setattr(versions, "KEEP", 3)
    c, as_ = api
    ok(c.post(M, json={"name": "a", "sql": SQL}), 201)
    for i in range(1, 6):
        ok(c.put(f"{M}/a", json={"sql": f"{SQL} LIMIT {i}"}))
    assert [v["content"]["sql"][-1] for v in ok(c.get(f"{M}/a/versions"))] == ["4", "3", "2"]
    as_("root", "admin")
    ok(c.delete("/api/projects/p1"), 204)
    with control_db.session_scope() as db:
        assert db.query(control_db.AssetVersion).count() == 0


def _widget(title: str, sql: str = SQL) -> dict:
    return {"title": title, "sql": sql, "chart": {"type": "table"}}


def test_a_dashboard_goes_back_with_its_widgets(api, control_db):
    c, as_ = api
    as_("ana", "analyst")
    d = ok(c.post("/api/dashboards", json={"name": "D", "widgets": [_widget("one"), _widget("two")]}), 201)
    url, (one, two) = f"/api/dashboards/{d['id']}", d["widgets"]
    ok(c.post(f"{url}/refresh", json={}))
    ok(c.patch(f"{url}/widgets/{one['id']}", json={"sql": f"{SQL} LIMIT 1"}))
    ok(c.delete(f"{url}/widgets/{two['id']}"), 204)
    ok(c.post(f"{url}/widgets", json=_widget("three")), 201)
    ok(c.patch(url, json={"name": "E"}))
    ok(c.patch(url, json={"name": "E"}))  # changes nothing
    versions = ok(c.get(f"{url}/versions"))
    assert [v["changes"] for v in versions] == [
        ["name"],
        ["widget 'three' added"],
        ["widget 'two' removed"],
        ["widget 'one' changed"],
    ]
    back = ok(c.post(f"{url}/versions/{versions[-1]['id']}/restore"))
    assert back["name"] == "D"
    assert [(w["id"], w["title"], w["sql"]) for w in back["widgets"]] == [
        (one["id"], "one", SQL),
        (two["id"], "two", SQL),
    ]
    with control_db.session_scope() as db:  # the results of the other version are gone
        assert db.query(control_db.DashboardResult).filter_by(widget_id=one["id"]).count() == 0
    assert ok(c.get(f"{url}/versions"))[0]["action"] == "restore"


def test_a_deleted_dashboard_comes_back_for_its_owner(api):
    c, as_ = api
    as_("ana", "analyst")
    d = ok(c.post("/api/dashboards", json={"name": "D", "widgets": [_widget("one")]}), 201)
    ok(c.delete(f"/api/dashboards/{d['id']}"), 204)
    (gone,) = ok(c.get("/api/deleted-dashboards"))
    assert (gone["id"], gone["name"], gone["deleted_by"]) == (d["id"], "D", "ana")
    restore = f"/api/dashboards/{d['id']}/versions/{gone['version_id']}/restore"
    as_("ana2", "analyst")
    assert ok(c.get("/api/deleted-dashboards")) == []
    assert c.post(restore).status_code == 403
    as_("view", "viewer")
    assert c.post(restore).status_code == 403
    as_("eng", "engineer")
    assert [x["id"] for x in ok(c.get("/api/deleted-dashboards"))] == [d["id"]]
    back = ok(c.post(restore))
    assert (back["id"], back["created_by"]) == (d["id"], "ana")
    assert [w["id"] for w in back["widgets"]] == [w["id"] for w in d["widgets"]]
    assert ok(c.get("/api/deleted-dashboards")) == []


def test_a_dashboard_does_not_go_back_to_a_query_that_is_gone(api, control_db):
    c, _ = api
    with control_db.session_scope() as db:
        db.add(control_db.SavedQuery(id="q1", name="q", sql=SQL, created_by="eng"))
        db.commit()
    w = {"title": "saved", "saved_query_id": "q1", "chart": {"type": "table"}}
    d = ok(c.post("/api/dashboards", json={"name": "D", "widgets": [w]}), 201)
    url = f"/api/dashboards/{d['id']}"
    ok(c.delete(f"{url}/widgets/{d['widgets'][0]['id']}"), 204)
    with control_db.session_scope() as db:
        db.delete(db.get(control_db.SavedQuery, "q1"))
        db.commit()
    (v,) = ok(c.get(f"{url}/versions"))
    r = c.post(f"{url}/versions/{v['id']}/restore")
    assert r.status_code == 422 and "Unknown saved query" in r.text
    assert ok(c.get(url))["widgets"] == []


def test_the_history_of_a_model_as_a_tool(api):
    from openlakehouse.routers import mcp

    c, _ = api
    ok(c.post(M, json={"name": "a", "sql": SQL}), 201)
    ok(c.put(f"{M}/a", json={"sql": f"{SQL} LIMIT 1"}))
    args = {"name": "model_history", "arguments": {"project": "lab", "model": "a"}}
    res = mcp.call_tool(Principal("eng", "eng", "engineer"), args)
    (v,) = res["structuredContent"]["versions"]
    assert (v["sql_before"], v["changed_by"], v["changes"]) == (SQL, "eng", ["sql"])
    assert "model_history" not in {t.name for t in mcp.visible_tools(Principal("ana", "ana", "analyst"))}
