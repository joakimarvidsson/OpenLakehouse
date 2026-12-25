"""Notebooks API (ADR-0019): RBAC, names/path traversal, editor auth, notebook-token cap and headless runs.

The API talks to the real notebook agent app (``openlakehouse_notebooks.server``) over an in-process
transport, backed by a temporary notebooks directory.
"""

from __future__ import annotations

import os
import types

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from starlette.testclient import TestClient as StarletteClient


@pytest.fixture
def env(control_db, tmp_path, monkeypatch):
    from openlakehouse import notebooks as nbmod
    from openlakehouse.config import get_settings
    from openlakehouse.db import Project, User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token
    from openlakehouse_notebooks import server, store

    root = tmp_path / "notebooks"
    root.mkdir()
    monkeypatch.setattr(server, "_store", store.NotebookStore(root))
    monkeypatch.setenv("OLH_NOTEBOOKS_AGENT_URL", "http://agent")
    monkeypatch.setenv("OLH_NOTEBOOKS_PUBLIC_PORT", "8081")
    get_settings.cache_clear()
    agent = StarletteClient(server.build_app(), base_url="http://agent")
    agent.__enter__()

    def fake_request(method, url, timeout=None, **kw):
        assert url.startswith("http://agent/")
        return agent.request(method, url[len("http://agent") :], **kw)

    def fake_get(url, timeout=None, **kw):
        return fake_request("GET", url, timeout=timeout, **kw)

    fake_httpx = types.SimpleNamespace(request=fake_request, get=fake_get, HTTPError=httpx.HTTPError)
    monkeypatch.setattr(nbmod, "httpx", fake_httpx)

    tokens = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer", "admin"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            tokens[role] = issue_token(u)[0]
        db.add(Project(name="research", description="", created_by="admin"))
        db.add(Project(name="Odd name.v2", description="", created_by="admin"))
        db.commit()
    client = TestClient(create_app(run_startup=False))
    yield {"client": client, "tokens": tokens, "root": root}
    agent.__exit__(None, None, None)


def _h(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def test_create_list_read_rename_delete_and_rbac(env):
    c, t = env["client"], env["tokens"]
    # engineers create from the template; viewers/analysts may not
    for role in ("viewer", "analyst"):
        r = c.post("/api/notebooks/research", json={"name": "nope"}, headers=_h(t[role]))
        assert r.status_code == 403, r.text
    r = c.post("/api/notebooks/research", json={"name": "gold"}, headers=_h(t["engineer"]))
    assert r.status_code == 201, r.text
    assert r.json()["file"] == "research/gold.py"
    assert (env["root"] / "research" / "gold.py").read_text().count("fct_daily_features") >= 2
    # duplicate
    assert c.post("/api/notebooks/research", json={"name": "gold"}, headers=_h(t["admin"])).status_code == 409
    # everyone lists and reads
    for role in ("viewer", "analyst", "engineer", "admin"):
        lst = c.get("/api/notebooks/research", headers=_h(t[role]))
        assert lst.status_code == 200 and [n["name"] for n in lst.json()] == ["gold"]
        src = c.get("/api/notebooks/research/gold", headers=_h(t[role]))
        assert src.status_code == 200 and "marimo.App" in src.json()["source"]
    # writes are engineer+
    for method, path, body in (
        ("PUT", "/api/notebooks/research/gold", {"source": "x = 1\n"}),
        ("POST", "/api/notebooks/research/gold/rename", {"to": "gold2"}),
        ("DELETE", "/api/notebooks/research/gold", None),
    ):
        r = c.request(method, path, json=body, headers=_h(t["analyst"]))
        assert r.status_code == 403, (method, path, r.text)
    r = c.put(
        "/api/notebooks/research/gold",
        json={"source": "import marimo\napp = marimo.App()\n"},
        headers=_h(t["engineer"]),
    )
    assert r.status_code == 200
    r = c.post("/api/notebooks/research/gold/rename", json={"to": "gold2"}, headers=_h(t["engineer"]))
    assert r.status_code == 200 and r.json()["name"] == "gold2"
    assert not (env["root"] / "research" / "gold.py").exists()
    assert c.delete("/api/notebooks/research/gold2", headers=_h(t["engineer"])).status_code == 204
    assert c.get("/api/notebooks/research/gold2", headers=_h(t["viewer"])).status_code == 404
    # unauthenticated
    assert c.get("/api/notebooks/research").status_code == 401
    assert c.get("/api/notebooks/nosuchproject", headers=_h(t["viewer"])).status_code == 404


@pytest.mark.parametrize(
    "name",
    ["../x", "x\n", "..", ".hidden", "a/b", "a\\b", "x.py", "a b", "", "-lead", "a" * 65, "%2e%2e", "ä"],
)
def test_invalid_names_rejected(env, name):
    c, t = env["client"], env["tokens"]
    r = c.post("/api/notebooks/research", json={"name": name}, headers=_h(t["engineer"]))
    assert r.status_code == 422, (name, r.text)
    assert not any(p.name != "research" for p in env["root"].iterdir())


def test_path_traversal_in_url_and_rename(env):
    c, t = env["client"], env["tokens"]
    assert c.post("/api/notebooks/research", json={"name": "ok"}, headers=_h(t["engineer"])).status_code == 201
    for path in ("/api/notebooks/research/..%2F..%2Fetc%2Fpasswd", "/api/notebooks/research/%2e%2e"):
        assert c.get(path, headers=_h(t["viewer"])).status_code in (404, 422)
    r = c.post("/api/notebooks/research/ok/rename", json={"to": "../../escape"}, headers=_h(t["engineer"]))
    assert r.status_code == 422
    assert sorted(p.name for p in (env["root"] / "research").iterdir()) == ["ok.py"]


def test_project_with_unsafe_name_uses_id_directory(env):
    c, t = env["client"], env["tokens"]
    r = c.post("/api/notebooks/Odd name.v2", json={"name": "n1", "template": "blank"}, headers=_h(t["engineer"]))
    assert r.status_code == 201, r.text
    assert r.json()["project_dir"].startswith("project-")
    assert r.json()["project"] == "Odd name.v2"


def test_symlinks_planted_by_kernel_code_are_refused(env, tmp_path):
    c, t = env["client"], env["tokens"]
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET")
    os.mkdir(env["root"] / "research")
    os.symlink(secret, env["root"] / "research" / "leak.py")
    os.symlink(tmp_path, env["root"] / "linked")
    assert c.get("/api/notebooks/research/leak", headers=_h(t["viewer"])).status_code == 422
    assert [n["name"] for n in c.get("/api/notebooks/research", headers=_h(t["viewer"])).json()] == []
    r = c.put("/api/notebooks/research/leak", json={"source": "pwned"}, headers=_h(t["engineer"]))
    assert r.status_code == 422 and secret.read_text() == "TOP SECRET"
    # a project directory that is a symlink is refused as well (no project named "linked" → 404 first)
    from openlakehouse_notebooks import store

    with pytest.raises(store.Invalid):
        store.NotebookStore(env["root"]).list("linked")


def test_unknown_template_rejected(env):
    c, t = env["client"], env["tokens"]
    r = c.post("/api/notebooks/research", json={"name": "x", "template": "nope"}, headers=_h(t["engineer"]))
    assert r.status_code == 422
    names = {x["name"] for x in c.get("/api/notebook-templates", headers=_h(t["viewer"])).json()}
    assert {"gold-features", "train-and-compare", "blank"} <= names


def test_editor_session_cookie_and_nginx_auth(env):
    c, t = env["client"], env["tokens"]
    assert c.post("/api/notebooks/research", json={"name": "gold"}, headers=_h(t["engineer"])).status_code == 201
    # analysts and viewers may not open the interactive editor
    for role in ("viewer", "analyst"):
        assert c.post("/api/notebooks/research/gold/session", headers=_h(t[role])).status_code == 403
    assert c.post("/api/notebooks/research/missing/session", headers=_h(t["engineer"])).status_code == 404
    r = c.post("/api/notebooks/research/gold/session", headers=_h(t["admin"]))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == "/notebooks/?file=research/gold.py" and body["port"] == 8081
    set_cookie = r.headers["set-cookie"]
    assert "olh_nb=" in set_cookie and "HttpOnly" in set_cookie and "Path=/notebooks" in set_cookie
    assert "samesite=strict" in set_cookie.lower()
    cookie = set_cookie.split("olh_nb=")[1].split(";")[0]
    claims = jwt.decode(cookie, options={"verify_signature": False})
    assert claims["typ"] == "nb" and claims["usr"] == "admin"

    auth = "/api/notebook-server/auth"
    fresh = TestClient(c.app)
    assert fresh.get(auth).status_code == 401  # no cookie
    assert fresh.get(auth, cookies={"olh_nb": "garbage"}).status_code == 401
    # a regular session token is not a notebook session
    assert fresh.get(auth, cookies={"olh_nb": t["admin"]}).status_code == 401
    ok = fresh.get(auth, cookies={"olh_nb": cookie})
    assert ok.status_code == 204 and ok.headers["X-OLH-User"] == "admin"

    # a notebook token of an analyst (e.g. from a run) does not open the editor
    from openlakehouse.security import Principal, issue_notebook_token

    users = {u["username"]: u["id"] for u in c.get("/api/users", headers=_h(t["admin"])).json()}
    analyst_nb = issue_notebook_token(Principal(users["analyst"], "analyst", "analyst"), 60, "run")
    assert fresh.get(auth, cookies={"olh_nb": analyst_nb}).status_code == 403
    # sign-out clears the cookie
    out = c.delete("/api/notebook-server/session")
    assert out.status_code == 204 and 'olh_nb=""' in out.headers["set-cookie"]


def test_notebook_tokens_are_capped_and_cannot_mint_sessions_or_runs(env):
    c, t = env["client"], env["tokens"]
    from openlakehouse.security import Principal, issue_notebook_token

    users = {u["username"]: u["id"] for u in c.get("/api/users", headers=_h(t["admin"])).json()}
    nb_admin = issue_notebook_token(Principal(users["admin"], "admin", "admin"), 60, "edit")
    me = c.get("/api/auth/me", headers=_h(nb_admin))
    assert me.status_code == 200 and me.json()["role"] == "engineer"
    # admin-only routes are closed to notebook code, even an admin's
    assert c.get("/api/users", headers=_h(nb_admin)).status_code == 403
    assert c.post("/api/notebooks/research", json={"name": "fromnb"}, headers=_h(nb_admin)).status_code == 201
    assert c.post("/api/notebooks/research/fromnb/session", headers=_h(nb_admin)).status_code == 403
    assert c.post("/api/notebooks/research/fromnb/run", headers=_h(nb_admin)).status_code == 403
    expired = issue_notebook_token(Principal(users["admin"], "admin", "admin"), -5, "edit")
    assert c.get("/api/auth/me", headers=_h(expired)).status_code == 401


PROBE = """import marimo

app = marimo.App()


@app.cell
def _():
    import jwt
    from openlakehouse_sdk.notebook import current_token

    claims = jwt.decode(current_token(), options={"verify_signature": False})
    who = claims["usr"]
    typ = claims["typ"]
    lifetime = claims["exp"] - claims["iat"]
    answer = 6 * 7
    return answer, lifetime, typ, who


@app.cell
def _(answer):
    answer * 2
    return
"""

FAILING = """import marimo

app = marimo.App()


@app.cell
def _():
    raise ValueError("boom from the notebook")
    return
"""


def test_run_executes_as_the_caller_with_a_short_lived_notebook_token(env):
    c, t = env["client"], env["tokens"]
    assert (
        c.post(
            "/api/notebooks/research", json={"name": "probe", "source": PROBE}, headers=_h(t["engineer"])
        ).status_code
        == 201
    )
    r = c.post("/api/notebooks/research/probe/run", json={"timeout_s": 60}, headers=_h(t["viewer"]))
    assert r.status_code == 200, r.text
    res = r.json()
    assert res["ok"] is True, res
    assert res["values"]["who"] == "viewer" and res["values"]["typ"] == "nb" and res["values"]["answer"] == 42
    assert res["values"]["lifetime"] <= 60 + 60
    assert any(">84<" in o.get("data", "") for o in res["outputs"]), res["outputs"]
    # the run used a private copy: nothing was written next to the notebook
    assert sorted(p.name for p in (env["root"] / "research").iterdir()) == ["probe.py"]

    assert (
        c.post(
            "/api/notebooks/research", json={"name": "bad", "source": FAILING}, headers=_h(t["engineer"])
        ).status_code
        == 201
    )
    res = c.post("/api/notebooks/research/bad/run", headers=_h(t["analyst"])).json()
    assert res["ok"] is False and "boom from the notebook" in res["error"]
    assert c.post("/api/notebooks/research/bad/run").status_code == 401


def test_status_reports_agent(env):
    c, t = env["client"], env["tokens"]
    from openlakehouse import integrations

    integrations._cache = None
    st = c.get("/api/notebook-server/status", headers=_h(t["viewer"])).json()
    assert st["configured"] is True and st["can_edit"] is False and st["public_port"] == 8081


def test_agent_unavailable_is_503(control_db, monkeypatch):
    from openlakehouse import notebooks as nbmod
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_NOTEBOOKS_AGENT_URL", "http://127.0.0.1:9")
    get_settings.cache_clear()

    def boom(*a, **k):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(nbmod, "httpx", types.SimpleNamespace(request=boom, HTTPError=httpx.HTTPError))
    with pytest.raises(Exception) as e:
        nbmod.AgentClient().request("GET", "/templates")
    assert getattr(e.value, "status_code", None) == 503


def test_history_and_undo(env, control_db):
    c, h = env["client"], _h(env["tokens"]["engineer"])
    base = "/api/notebooks/research"
    file = env["root"] / "research" / "n.py"

    def history(name="n"):
        r = c.get(f"{base}/{name}/versions", headers=h)
        assert r.status_code == 200, r.text
        return r.json()

    assert c.post(base, json={"name": "n", "source": "x = 1\n"}, headers=h).status_code == 201
    assert history() == []
    c.put(f"{base}/n", json={"source": "x = 1\n"}, headers=h)
    assert history() == []  # nothing changed
    c.put(f"{base}/n", json={"source": "x = 2\n"}, headers=h)
    # The editor writes the file itself: what it opened is one version, however often it is opened.
    for _ in range(2):
        assert c.post(f"{base}/n/session", headers=h).status_code == 200
    assert [v["action"] for v in history()] == ["update"]  # the editor has not changed anything yet
    file.write_text("x = 3\n")
    got = history()
    assert [(v["action"], v["content"]["source"], v["changes"]) for v in got] == [
        ("edit", "x = 2\n", ["source"]),
        ("update", "x = 1\n", ["source"]),
    ]
    assert (got[0]["written_by"], got[1]["written_by"]) == ("engineer", "unknown")

    r = c.post(f"{base}/n/versions/{got[1]['id']}/restore", headers=h)
    assert r.status_code == 200 and file.read_text() == "x = 1\n"
    assert history()[0]["content"]["source"] == "x = 3\n"
    assert c.post(f"{base}/n/versions/{got[1]['id']}/restore", headers=h).status_code == 409
    assert c.post(f"{base}/n/versions/nope/restore", headers=h).status_code == 404

    assert c.post(f"{base}/n/rename", json={"to": "m"}, headers=h).status_code == 200
    assert len(history("m")) == 3 and c.get(f"{base}/n/versions", headers=h).status_code == 404
    assert c.delete(f"{base}/m", headers=h).status_code == 204
    (gone,) = c.get("/api/projects/research/deleted-notebooks", headers=h).json()
    assert (gone["name"], gone["deleted_by"]) == ("m", "engineer")
    assert c.post(f"{base}/m/versions/{gone['version_id']}/restore", headers=h).status_code == 200
    assert (env["root"] / "research" / "m.py").read_text() == "x = 1\n"
    assert c.get("/api/projects/research/deleted-notebooks", headers=h).json() == []
    for path in (f"{base}/m/versions", "/api/projects/research/deleted-notebooks"):
        assert c.get(path, headers=_h(env["tokens"]["analyst"])).status_code == 403


def test_notebooks_in_the_project_files(env, monkeypatch):
    from openlakehouse import notebooks as nbmod
    from openlakehouse.config import get_settings
    from openlakehouse.routers import project_files as router
    from sqlalchemy.exc import IntegrityError
    from sqlalchemy.orm import Session

    c, h = env["client"], _h(env["tokens"]["engineer"])
    url, folder = "/api/projects/research/files", env["root"] / "research"

    def put(files, **kw):
        return c.post(url, json={"files": files, "dry_run": False, **kw}, headers=h)

    for name, code in (("a", "x = 1\n"), ("b", "y = 1\n")):
        c.post("/api/notebooks/research", json={"name": name, "source": code}, headers=h)
    files = c.get(url, headers=h).json()["files"]
    assert files["notebooks/a.py"] == "x = 1\n"
    root = {"openlakehouse.json": files["openlakehouse.json"]}
    want = {**root, "notebooks/a.py": "x = 2\r\n", "notebooks/c.py": "z = 1\n"}
    plan = c.post(url, json={"files": want}, headers=h).json()
    assert [(x["name"], x["action"]) for x in plan["changes"]] == [("a", "update"), ("c", "create"), ("b", "only_here")]
    assert (folder / "a.py").read_text() == "x = 1\n" and not (folder / "c.py").exists()

    # Nothing stays when a later step fails: the second notebook, or the commit.
    real = nbmod.AgentClient.request

    def fails(self, method, path, *a, **kw):
        if method == "POST" and path.endswith("/c"):
            raise router.HTTPException(503, "Notebook server unavailable")
        return real(self, method, path, *a, **kw)

    with monkeypatch.context() as m:
        m.setattr(nbmod.AgentClient, "request", fails)
        assert put(want).status_code == 503
    assert (folder / "a.py").read_text() == "x = 1\n"
    with monkeypatch.context() as m:

        def broken(self):
            raise IntegrityError("x", {}, Exception())

        m.setattr(Session, "commit", broken)
        assert put({**want, "models/m.sql": "SELECT 1 AS n"}).status_code == 409
    assert (folder / "a.py").read_text() == "x = 1\n" and not (folder / "c.py").exists()
    assert c.get("/api/notebooks/research/a/versions", headers=h).json() == []

    assert put(want).json()["applied"] is True
    assert (folder / "a.py").read_text() == "x = 2\n" and (folder / "c.py").exists() and (folder / "b.py").exists()
    (v,) = c.get("/api/notebooks/research/a/versions", headers=h).json()
    assert (v["action"], v["content"]["source"]) == ("update", "x = 1\n")
    assert put(want).json()["applied"] is False

    for path, message in (("notebooks/no good.py", "a notebook name"), ("notebooks/.x.py", "a notebook name")):
        r = put({**root, path: "x"})
        assert r.status_code == 422 and message in r.json()["detail"]
    assert "1 MiB" in put({**root, "notebooks/a.py": "é" * 600_000}).json()["detail"]

    # Without a notebook server the rest still works; when it does not answer, notebooks must not seem to be gone.
    monkeypatch.setattr(nbmod.httpx, "request", lambda *a, **kw: (_ for _ in ()).throw(httpx.ConnectError("down")))
    assert c.get(url, headers=h).status_code == 503
    monkeypatch.delenv("OLH_NOTEBOOKS_AGENT_URL")
    get_settings.cache_clear()
    assert set(c.get(url, headers=h).json()["files"]) == set(root)
    assert put(root).status_code == 200 and put(want).status_code == 503
