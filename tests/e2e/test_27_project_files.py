"""Projects as text files (ADR-0087): export one project, import it into another, build it there."""

from __future__ import annotations

import io
import zipfile

import pytest


@pytest.fixture(scope="module")
def projects(users, suffix):
    eng = users["engineer"]
    src, dst = f"files_{suffix}", f"files_copy_{suffix}"
    for name in (src, dst):
        eng.ok("POST", "/projects", json={"name": name, "description": "project files e2e"})
    base = f"/projects/{src}/models"
    eng.ok("POST", base, json={"name": "nums", "sql": "SELECT 1 AS n UNION ALL SELECT 2"})
    eng.ok(
        "POST",
        base,
        json={
            "name": "total",
            "sql": "SELECT sum(n) AS total FROM {{ ref('nums') }}",
            "tests": [{"type": "min_rows", "min_rows": 1}],
        },
    )
    eng.ok("POST", f"/notebooks/{src}", json={"name": "look", "source": "x = 1\n"})
    dash = eng.ok("POST", "/dashboards", json={"name": f"Totals {suffix}", "project": src})
    widget = {
        "title": "Two",
        "sql": "SELECT 2 AS n",
        "engine": "duckdb",
        "chart": {"type": "table"},
        "position": {"x": 0, "y": 0, "w": 6, "h": 4},
    }
    eng.ok("POST", f"/dashboards/{dash['id']}/widgets", json=widget)
    yield src, dst
    for d in eng.ok("GET", "/dashboards"):
        if d["name"] == f"Totals {suffix}":
            eng.delete(f"/dashboards/{d['id']}")


def _actions(res: dict) -> dict[str, str]:
    return {c["name"]: c["action"] for c in res["changes"]}


def test_a_project_moves_as_files_and_builds(users, suffix, projects):
    src, dst = projects
    eng, ana = users["engineer"], users["analyst"]
    files = ana.ok("GET", f"/projects/{src}/files")["files"]
    assert files["models/total.sql"] == "SELECT sum(n) AS total FROM {{ ref('nums') }}\n"
    with zipfile.ZipFile(io.BytesIO(ana.ok("GET", f"/projects/{src}/files.zip").content)) as z:
        assert {n: z.read(n).decode() for n in z.namelist()} == files

    url = f"/projects/{dst}/files"
    assert users["viewer"].get(url).status_code == 403
    assert ana.post(url, json={"files": files}).status_code == 403
    plan = eng.ok("POST", url, json={"files": files})
    assert not plan["applied"] and eng.ok("GET", f"/projects/{dst}/models") == []
    done = eng.ok("POST", url, json={"files": files, "dry_run": False, "expected_state": plan["state"]})
    assert done["applied"]
    assert _actions(done) == {"nums": "create", "total": "create", f"Totals {suffix}": "create", "look": "create"}
    assert ana.ok("GET", f"/notebooks/{dst}/look")["source"] == "x = 1\n"

    run = eng.ok("POST", f"/projects/{dst}/models/build", json={})
    eng.assert_succeeded(run["id"])
    got = ana.ok("POST", "/sql/execute", json={"sql": f"SELECT total FROM lakehouse.mdl_{dst}.total"})
    assert [[int(v) for v in r] for r in got["rows"]] == [[3]]


def test_an_import_can_be_undone_and_deletes_nothing(users, projects):
    src, _ = projects
    eng = users["engineer"]
    url = f"/projects/{src}/files"
    files = eng.ok("GET", url)["files"]
    assert set(_actions(eng.ok("POST", url, json={"files": files, "dry_run": False})).values()) == {"unchanged"}
    changed = {k: v for k, v in files.items() if not k.startswith("dashboards/")}
    changed["models/nums.sql"] = "SELECT 5 AS n\n"
    changed["notebooks/look.py"] = "x = 2\n"
    res = eng.ok("POST", url, json={"files": changed, "dry_run": False})
    assert sorted(_actions(res).values()) == ["only_here", "unchanged", "update", "update"]
    assert eng.ok("GET", url)["files"]["models/nums.sql"] == "SELECT 5 AS n\n"
    versions = eng.ok("GET", f"/projects/{src}/models/nums/versions")
    eng.ok("POST", f"/projects/{src}/models/nums/versions/{versions[0]['id']}/restore")
    versions = eng.ok("GET", f"/notebooks/{src}/look/versions")
    eng.ok("POST", f"/notebooks/{src}/look/versions/{versions[0]['id']}/restore")
    assert eng.ok("GET", url)["files"] == files


def test_a_deleted_notebook_comes_back(users, projects):
    src, _ = projects
    eng = users["engineer"]
    eng.ok("DELETE", f"/notebooks/{src}/look")
    (gone,) = eng.ok("GET", f"/projects/{src}/deleted-notebooks")
    assert gone["name"] == "look"
    eng.ok("POST", f"/notebooks/{src}/look/versions/{gone['version_id']}/restore")
    assert eng.ok("GET", f"/notebooks/{src}/look")["source"] == "x = 1\n"
