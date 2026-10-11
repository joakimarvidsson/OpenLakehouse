"""Notebooks (ADR-0019): template notebook executed headlessly in the notebook container as the caller, role
enforcement for notebook code, and authentication of the notebook origin (nginx auth_request).

Requires the Gold tables from ``test_01_slice`` (run in the same session).
"""

from __future__ import annotations

import os

import httpx
import pytest

from .conftest import API

NB_ORIGIN = os.environ.get("OLH_E2E_NOTEBOOKS", API.rsplit("/api", 1)[0].replace(":8080", ":8081"))

CTAS_TEMPLATE = """import marimo

app = marimo.App()


@app.cell
def _():
    from openlakehouse_sdk import ApiError
    from openlakehouse_sdk.notebook import connect

    olh = connect()
    me = olh.whoami()
    try:
        olh.sql("CREATE TABLE lakehouse.sbx_notebooks.{table} AS SELECT 1 AS x")
        write_status = 200
        write_error = ""
    except ApiError as e:
        write_status = e.status
        write_error = e.detail
    return me, write_error, write_status


@app.cell
def _(me):
    user = me["username"]
    role = me["role"]
    return role, user
"""


@pytest.fixture(scope="module")
def project(users, suffix):
    name = f"nb-e2e-{suffix}"
    users["engineer"].ok("POST", "/projects", json={"name": name, "description": "notebooks e2e"})
    return name


@pytest.fixture(scope="module")
def gold_rows(admin):
    return admin.ok(
        "POST", "/sql/execute", json={"sql": "SELECT count(*) FROM lakehouse.gld_markets.fct_daily_features"}
    )["rows"][0][0]


def test_notebook_server_is_healthy(admin):
    services = {s["name"]: s for s in admin.ok("GET", "/health")["services"]}
    assert services["notebooks"]["status"] == "up", services.get("notebooks")
    st = admin.ok("GET", "/notebook-server/status")
    assert st["configured"] and st["reachable"] and st["can_edit"]
    caps = {c["feature"]: c for c in admin.ok("GET", "/capabilities")}
    assert caps["Notebooks (Marimo)"]["status"] == "implemented" and caps["Notebooks (Marimo)"]["active"]


def test_template_notebook_runs_sql_on_gold_as_the_caller(users, project, gold_rows):
    eng = users["engineer"]
    created = eng.ok("POST", f"/notebooks/{project}", json={"name": "gold_features", "template": "gold-features"})
    assert created["file"] == f"{project}/gold_features.py"
    listed = users["viewer"].ok("GET", f"/notebooks/{project}")
    assert [n["name"] for n in listed] == ["gold_features"]
    src = users["viewer"].ok("GET", f"/notebooks/{project}/gold_features")["source"]
    assert "gld_markets.fct_daily_features" in src and "alt.Chart" in src

    res = eng.ok("POST", f"/notebooks/{project}/gold_features/run", json={"timeout_s": 240})
    assert res["ok"] is True, (res.get("error"), res.get("traceback"), res.get("log"))
    assert res["values"]["row_count"] == gold_rows > 0
    assert res["values"]["features"]["kind"] == "dataframe" and res["values"]["features"]["rows"] == gold_rows
    assert res["values"]["user"] == res["user"] and res["values"]["role"] == "engineer"
    kinds = {o.get("kind") for o in res["outputs"]}
    assert "chart" in {o.get("kind") for o in res["outputs"]} or any(
        "vega" in (o.get("data") or "") for o in res["outputs"]
    ), kinds

    # an analyst runs the same notebook with their own identity
    res = users["analyst"].ok("POST", f"/notebooks/{project}/gold_features/run", json={"timeout_s": 240})
    assert res["ok"] is True and res["values"]["role"] == "analyst" and res["values"]["row_count"] == gold_rows


@pytest.mark.parametrize("role", ["viewer", "analyst"])
def test_notebook_code_cannot_write_with_a_non_writer_role(users, project, suffix, role):
    eng = users["engineer"]
    name = f"ctas_{role}"
    table = f"nb_{role}_{suffix}"
    eng.ok("POST", f"/notebooks/{project}", json={"name": name, "source": CTAS_TEMPLATE.replace("{table}", table)})
    res = users[role].ok("POST", f"/notebooks/{project}/{name}/run", json={"timeout_s": 120})
    assert res["ok"] is True, (res.get("error"), res.get("log"))
    assert res["values"]["role"] == role
    assert res["values"]["write_status"] == 403, res["values"]
    # nothing was created
    tables = (
        [t["name"] for t in users["admin"].ok("GET", "/catalog/namespaces/sbx_notebooks/tables")]
        if any(n["name"] == "sbx_notebooks" for n in users["admin"].ok("GET", "/catalog/namespaces"))
        else []
    )
    assert table not in tables


def test_notebook_tokens_are_capped_below_admin(admin, users, project):
    src = (
        "import marimo\n\napp = marimo.App()\n\n\n@app.cell\ndef _():\n"
        "    from openlakehouse_sdk import ApiError\n    from openlakehouse_sdk.notebook import connect\n\n"
        "    olh = connect()\n    try:\n        olh._request('GET', '/users')\n        users_status = 200\n"
        "    except ApiError as e:\n        users_status = e.status\n"
        "    try:\n        olh.run_notebook('" + project + "', 'gold_features')\n        run_status = 200\n"
        "    except ApiError as e:\n        run_status = e.status\n"
        "    role = olh.whoami()['role']\n    return role, run_status, users_status\n"
    )
    users["engineer"].ok("POST", f"/notebooks/{project}", json={"name": "cap_probe", "source": src})
    res = admin.ok("POST", f"/notebooks/{project}/cap_probe/run", json={"timeout_s": 120})
    assert res["ok"] is True, res.get("error")
    assert res["values"] == {"role": "engineer", "users_status": 403, "run_status": 403} | {
        k: v for k, v in res["values"].items() if k not in ("role", "users_status", "run_status")
    }


def test_notebook_rbac_and_names(users, project):
    for role in ("viewer", "analyst"):
        r = users[role].post(f"/notebooks/{project}", json={"name": "x"})
        assert r.status_code == 403
        r = users[role].delete(f"/notebooks/{project}/gold_features")
        assert r.status_code == 403
        r = users[role].post(f"/notebooks/{project}/gold_features/session")
        assert r.status_code == 403
    for bad in ("../escape", "a b", ".hidden", "x.py"):
        r = users["engineer"].post(f"/notebooks/{project}", json={"name": bad})
        assert r.status_code == 422, (bad, r.text)
    r = users["engineer"].get(f"/notebooks/{project}/..%2F..%2Fetc%2Fpasswd")
    assert r.status_code in (404, 422)
    eng = users["engineer"]
    eng.ok("POST", f"/notebooks/{project}", json={"name": "tmp_nb", "template": "blank"})
    eng.ok("POST", f"/notebooks/{project}/tmp_nb/rename", json={"to": "tmp_nb2"})
    assert eng.delete(f"/notebooks/{project}/tmp_nb2").status_code == 204
    assert eng.get(f"/notebooks/{project}/tmp_nb2").status_code == 404


def test_notebook_origin_requires_a_notebook_session(users, project):
    # no cookie, a bogus cookie, or a regular API token: denied before reaching marimo
    for kw in (
        {},
        {"cookies": {"olh_nb": "bogus"}},
        {"headers": {"Authorization": users["admin"].headers["Authorization"]}},
    ):
        r = httpx.get(f"{NB_ORIGIN}/notebooks/", timeout=30, **kw)
        assert r.status_code == 401, (kw.keys(), r.status_code, r.text[:200])
        assert "marimo" not in r.text.lower()
    r = httpx.get(f"{NB_ORIGIN}/notebooks/api/home/workspace_files", timeout=30)
    assert r.status_code == 401
    # websocket upgrade without a session
    r = httpx.get(
        f"{NB_ORIGIN}/notebooks/ws?session_id=x",
        headers={
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Version": "13",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
        },
        timeout=30,
    )
    assert r.status_code == 401
    # an engineer's session cookie opens the editor
    s = users["engineer"].post(f"/notebooks/{project}/gold_features/session")
    assert s.status_code == 200, s.text
    cookie = s.cookies.get("olh_nb")
    assert cookie and "httponly" in s.headers["set-cookie"].lower()
    path = s.json()["path"]
    r = httpx.get(f"{NB_ORIGIN}{path}", cookies={"olh_nb": cookie}, timeout=60)
    assert r.status_code == 200 and "marimo" in r.text.lower()
    assert r.headers.get("x-frame-options") == "DENY"
    # the workspace origin does not serve the editor
    r = httpx.get(f"{API.rsplit('/api', 1)[0]}/notebooks/", cookies={"olh_nb": cookie}, timeout=30)
    assert "marimo" not in r.text.lower()


def test_marimo_and_agent_ports_are_not_reachable_from_the_platform_network():
    # The notebook container is only on the internal notebooks network (api + web).
    for port in (2718, 2719):
        with pytest.raises(httpx.HTTPError):
            httpx.get(f"http://notebooks:{port}/", timeout=5)
