"""Projects as text files (ADR-0087): out and in again, what an import changes, and what it leaves alone."""

from __future__ import annotations

import io
import json
import zipfile

import pytest
from openlakehouse import project_files as pf
from test_dashboards import PARAMS, WIDGETS, client, lake  # noqa: F401 - fixtures
from test_versions import SQL, M, api, ok  # noqa: F401 - the project "lab"

F = "/api/projects/lab/files"


@pytest.fixture
def filled(api, control_db):  # noqa: F811
    c, as_ = api
    tests = [{"type": "min_rows", "min_rows": 1}]
    ok(c.post(M, json={"name": "a", "sql": SQL + "\n\n", "description": "Prices, é", "tests": tests}), 201)
    ok(c.post(M, json={"name": "b", "sql": "SELECT * FROM {{ ref('a') }}", "namespace": "mdl_shared"}), 201)
    q = ok(c.post("/api/sql/saved", json={"name": "all", "sql": "SELECT 1 AS n"}), 201)
    widgets = [*WIDGETS, {"title": "Saved", "saved_query_id": q["id"], "chart": {"type": "kpi", "y": ["n"]}}]
    board = {
        "name": "Markets & more",
        "project": "lab",
        "parameters": PARAMS,
        "widgets": widgets,
        "refresh_cron": "0 6 * * *",
    }
    d = ok(c.post("/api/dashboards", json=board), 201)
    ok(c.post("/api/dashboards", json={"name": "Elsewhere"}), 201)
    return c, as_, d


def put(c, files, status=200, **kw):
    return ok(c.post(F, json={"files": files, **kw}), status)


def actions(res):
    return {f"{x['kind']} {x['name']}": x["action"] for x in res["changes"]}


def test_the_files_are_readable_and_stable(filled):
    c, _, _ = filled
    got = ok(c.get(F))
    assert sorted(got["files"]) == [
        "dashboards/markets-more/01-rows.sql",
        "dashboards/markets-more/02-close.sql",
        "dashboards/markets-more/03-saved.sql",
        "dashboards/markets-more/dashboard.json",
        "models/a.json",
        "models/a.sql",
        "models/b.json",
        "models/b.sql",
        "openlakehouse.json",
    ]
    assert got["files"]["models/a.sql"] == SQL + "\n" and "Prices, é" in got["files"]["models/a.json"]
    assert got["files"]["dashboards/markets-more/03-saved.sql"] == "SELECT 1 AS n\n"
    everything = json.dumps(got["files"])
    assert "created" not in everything and "updated" not in everything and '\\"id\\"' not in everything
    r = c.get(f"{F}.zip")
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert {n: z.read(n).decode() for n in z.namelist()} == got["files"]
    assert c.get(f"{F}.zip").content == r.content


def test_importing_what_was_exported_changes_nothing(filled):
    c, _, d = filled
    ok(c.delete(f"/api/dashboards/{d['id']}/widgets/{d['widgets'][0]['id']}"), 204)
    files = ok(c.get(F))["files"]
    crlf = {k: v.replace("\n", "\r\n") if k.endswith(".sql") else v for k, v in files.items()}
    res = put(c, {**crlf, "README.md": "# Hi"}, dry_run=False)
    assert set(actions(res).values()) == {"unchanged"} and res["applied"] is False and res["ignored"] == ["README.md"]
    assert ok(c.get(f"{M}/a"))["sql"] == SQL + "\n\n" and ok(c.get(f"{M}/a/versions")) == []


def test_an_import_into_an_empty_project_makes_everything(filled, control_db):
    c, _, _ = filled
    files = ok(c.get(F))["files"]
    with control_db.session_scope() as db:
        db.add(control_db.Project(id="p2", name="copy", created_by="eng"))
        db.commit()
    url = "/api/projects/copy/files"
    dry = ok(c.post(url, json={"files": files}))
    assert dry["applied"] is False and set(actions(dry).values()) == {"create"}
    assert ok(c.get("/api/projects/copy/models")) == [] and len(ok(c.get("/api/dashboards"))) == 2
    done = ok(c.post(url, json={"files": files, "dry_run": False, "expected_state": dry["state"]}))
    assert done["applied"] is True
    assert ok(c.get(url))["files"] == {
        **files,
        "openlakehouse.json": files["openlakehouse.json"].replace("lab", "copy"),
    }
    # A model in the project's own schema moves along; one with a schema of its own stays there.
    assert {m["name"]: m["namespace"] for m in ok(c.get("/api/projects/copy/models"))} == {
        "a": "mdl_copy",
        "b": "mdl_shared",
    }
    (made,) = ok(c.get("/api/dashboards?project=copy"))
    full = ok(c.get(f"/api/dashboards/{made['id']}"))
    assert full["created_by"] == "eng" and full["next_refresh_at"] and full["widgets"][2]["sql"] == "SELECT 1 AS n"
    assert ok(c.post(f"/api/dashboards/{made['id']}/refresh", json={}))["results"][full["widgets"][0]["id"]][
        "rows"
    ] == [[5]]


def test_an_import_changes_only_what_differs_and_can_be_undone(filled):
    c, _, d = filled
    files = ok(c.get(F))["files"]
    files["models/a.sql"] = SQL + " LIMIT 1"
    files["dashboards/markets-more/01-rows.sql"] = "SELECT 7 AS n"
    files["models/new.sql"] = "SELECT * FROM {{ ref('b') }}"  # a model needs no JSON file
    res = put(c, files, dry_run=False)
    assert actions(res) == {
        "model a": "update",
        "model b": "unchanged",
        "model new": "create",
        "dashboard Markets & more": "update",
    }
    by = {x["name"]: x["changes"] for x in res["changes"]}
    assert by["a"] == ["sql"] and by["Markets & more"] == ["widget 'Rows' changed"]
    a = ok(c.get(f"{M}/a"))
    assert (a["description"], len(a["tests"])) == ("Prices, é", 1)
    now = ok(c.get(f"/api/dashboards/{d['id']}"))
    assert [w["id"] for w in now["widgets"]] == [w["id"] for w in d["widgets"]]
    assert now["widgets"][2]["saved_query_id"] == d["widgets"][2]["saved_query_id"]
    (v,) = ok(c.get(f"/api/dashboards/{d['id']}/versions"))
    ok(c.post(f"/api/dashboards/{d['id']}/versions/{v['id']}/restore"))
    assert ok(c.get(f"/api/dashboards/{d['id']}"))["widgets"][0]["sql"] == WIDGETS[0]["sql"]


def test_nothing_is_deleted_and_nothing_is_saved_when_a_part_is_wrong(filled):
    c, _, _ = filled
    files = ok(c.get(F))["files"]
    few = {k: v for k, v in files.items() if not k.startswith(("models/a", "dashboards"))}
    assert actions(put(c, few, dry_run=False)) == {
        "model b": "unchanged",
        "model a": "only_here",
        "dashboard Markets & more": "only_here",
    }
    before = ok(c.get(F))["files"]
    board = "dashboards/markets-more/dashboard.json"
    for change, message in (
        ({"dashboards/markets-more/01-rows.sql": "DROP TABLE lakehouse.gld_markets.x"}, "Widget SQL rejected"),
        ({"dashboards/markets-more/01-rows.sql": " "}, "missing or empty"),
        ({"models/b.sql": "SELECT * FROM {{ ref('nope') }}"}, "unknown model"),
        ({"models/b.json": "{"}, "models/b.json: not valid JSON"),
        ({"models/b.json": '{"materialisation": "table"}'}, "unknown keys materialisation"),
        ({"models/b.json": '{"materialization": "view"}'}, "models/b"),
        ({"models/B-2.sql": "SELECT 1"}, "models/B-2"),
        ({"models/c.json": "{}"}, "models/c.sql is missing"),
        ({board: files[board].replace("0 6 * * *", "often")}, "refresh_cron"),
        (
            {"dashboards/x/dashboard.json": files[board].replace('"widgets": [', '"widgets": [], "x": [')},
            "unknown keys x",
        ),
        ({"openlakehouse.json": '{"format": 2}'}, "format 2 is not supported"),
    ):
        r = c.post(F, json={"files": {**files, "models/a.sql": "SELECT 2 AS n", **change}, "dry_run": False})
        assert r.status_code == 422 and message in r.json()["detail"], (change, r.text)
        assert ok(c.get(F))["files"] == before, change
    del files["openlakehouse.json"]
    assert "choose the folder" in put(c, files, 422)["detail"]


def test_only_engineers_import_and_not_over_somebody_elses_change(filled, control_db):
    c, as_, _ = filled
    got = ok(c.get(F))
    files = {**got["files"], "models/a.sql": "SELECT 3 AS n"}
    ok(c.put(f"{M}/b", json={"description": "meanwhile"}))
    assert "look at them again" in put(c, files, 409, dry_run=False, expected_state=got["state"])["detail"]
    for name, role in (("view", "viewer"), ("ana", "analyst")):
        as_(name, role)
        assert c.post(F, json={"files": files}).status_code == 403
        # viewers cannot read saved queries, so they do not get the SQL of widgets that use one either
        assert [c.get(F).status_code, c.get(f"{F}.zip").status_code] == [200 if role == "analyst" else 403] * 2
    as_("eng", "engineer")
    put(c, files, dry_run=False)
    with control_db.session_scope() as db:
        (e,) = [a for a in db.query(control_db.AuditEvent) if a.action == "project.import"]
        assert "update model a" in e.detail


def test_names_that_look_alike_get_their_own_folders():
    board = dict.fromkeys(pf.DASHBOARD_KEYS) | {"widgets": []}
    files = pf.to_files("p", [], [{**board, "name": n} for n in ("Sales!", "sales", "売上")], {})
    assert [d["name"] for d in pf.parse(files).dashboards] == ["Sales!", "sales", "売上"]
    assert {"dashboards/sales/dashboard.json", "dashboards/sales-2/dashboard.json"} <= set(files)
