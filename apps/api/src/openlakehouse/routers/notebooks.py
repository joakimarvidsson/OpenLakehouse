"""Notebooks (ADR-0019): per-project marimo notebooks, headless runs as the caller, editor sessions.

Roles: viewer+ list/read and run (a run executes the stored code with the caller's own identity);
engineer+ create/update/rename/delete and open the interactive editor (interactive code runs in the shared
notebook container, which can write the notebook files). Notebook tokens are capped at engineer and cannot
open sessions or start runs.
"""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from .. import integrations, versions
from ..config import get_settings
from ..db import Project, get_db
from ..notebooks import COOKIE, COOKIE_PATH, AgentClient, check_name, project_dir, resolve_project
from ..security import (
    Engineer,
    Principal,
    Viewer,
    audit,
    issue_notebook_token,
    principal_from_token,
    require_session,
)

router = APIRouter(tags=["notebooks"])

SessionViewer = Annotated[Principal, Depends(require_session("viewer"))]
SessionEngineer = Annotated[Principal, Depends(require_session("engineer"))]
DB = Annotated[Session, Depends(get_db)]


class CreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    template: str | None = Field("gold-features", max_length=64)
    source: str | None = Field(None, max_length=1024 * 1024)


class SaveIn(BaseModel):
    source: str = Field(max_length=1024 * 1024)


class RenameIn(BaseModel):
    to: str = Field(min_length=1, max_length=64)


class RunIn(BaseModel):
    timeout_s: int | None = Field(None, ge=5, le=3600)


def _out(item: dict[str, Any], project: str) -> dict[str, Any]:
    item = dict(item)
    item["project"] = project
    return item


def _source(proj: Project, name: str) -> str | None:
    try:
        return AgentClient().request("GET", f"/files/{project_dir(proj)}/{name}")["source"]
    except HTTPException as e:
        if e.status_code == 404:
            return None
        raise


def _target(db: Session, project: str, name: str | None = None) -> tuple[str, str, str]:
    proj = resolve_project(db, project)
    return proj.name, project_dir(proj), check_name(name) if name is not None else ""


def _keep(db: Session, proj: Project, name: str, action: str, by: str) -> dict[str, Any]:
    """Keep what the notebook is now, before it is changed (ADR-0088). Saved first, so that a change without an earlier
    version cannot happen; when the change then fails, a version without a difference is left, which is not shown."""
    now = AgentClient().request("GET", f"/files/{project_dir(proj)}/{name}")
    versions.keep_notebook(db, proj.id, name, now["source"], now["modified"], action, by)
    db.commit()
    return now


# --- editor access (nginx auth_request) -------------------------------------------------------------------


@router.get("/notebook-server/status")
def server_status(p: Viewer) -> dict[str, Any]:
    s = get_settings()
    st = integrations.status()["notebooks"]
    return {
        **st,
        "public_url": s.notebooks_public_url,
        "public_port": s.notebooks_public_port,
        "can_edit": p.has_role("engineer"),
    }


@router.get("/notebook-server/auth", include_in_schema=False)
def editor_auth(request: Request, db: DB) -> Response:
    """Called by nginx (``auth_request``) for every request to the notebook origin: the ``olh_nb`` cookie must
    hold a valid notebook token of an active user who may use the editor (engineer+)."""
    token = request.cookies.get(COOKIE)
    if not token:
        return Response(status_code=401)
    p = principal_from_token(token, db)
    uri = request.headers.get("X-Original-URI", "")[:300]
    if p is None or p.scope != "notebook":
        audit("notebook.editor", "denied", None, uri, "invalid or expired notebook session")
        return Response(status_code=401)
    if not p.has_role("engineer"):
        audit("notebook.editor", "denied", p.username, uri, f"requires role engineer, has {p.role}")
        return Response(status_code=403)
    return Response(status_code=204, headers={"X-OLH-User": p.username})


@router.delete("/notebook-server/session", status_code=204)
def end_editor_session() -> Response:
    """Clears the notebook-origin cookie (called on sign-out). No authentication needed to forget a cookie."""
    r = Response(status_code=204)
    r.delete_cookie(COOKIE, path=COOKIE_PATH, httponly=True, samesite="strict")
    return r


@router.get("/notebook-templates")
def templates(p: Viewer) -> list[dict[str, Any]]:
    return AgentClient().request("GET", "/templates")


# --- notebooks ----------------------------------------------------------------------------------------------


@router.get("/notebooks/{project}")
def list_notebooks(project: str, p: Viewer, db: DB) -> list[dict[str, Any]]:
    pname, pdir, _ = _target(db, project)
    return [_out(x, pname) for x in AgentClient().request("GET", f"/files/{pdir}")]


@router.post("/notebooks/{project}", status_code=201)
def create_notebook(project: str, body: CreateIn, p: Engineer, db: DB) -> dict[str, Any]:
    pname, pdir, name = _target(db, project, body.name)
    payload: dict[str, Any] = {"source": body.source} if body.source is not None else {"template": body.template}
    out = AgentClient().request("POST", f"/files/{pdir}/{name}", json=payload)
    audit("notebook.create", "allowed", p.username, f"{pname}/{name}", f"template={body.template}"[:200])
    return _out(out, pname)


@router.get("/notebooks/{project}/{name}")
def get_notebook(project: str, name: str, p: Viewer, db: DB) -> dict[str, Any]:
    pname, pdir, name = _target(db, project, name)
    return _out(AgentClient().request("GET", f"/files/{pdir}/{name}"), pname)


@router.put("/notebooks/{project}/{name}")
def save_notebook(project: str, name: str, body: SaveIn, p: Engineer, db: DB) -> dict[str, Any]:
    proj = resolve_project(db, project)
    pname, pdir, name = _target(db, project, name)
    if AgentClient().request("GET", f"/files/{pdir}/{name}")["source"] != body.source:
        _keep(db, proj, name, "update", p.username)
    out = AgentClient().request("PUT", f"/files/{pdir}/{name}", json={"source": body.source})
    audit("notebook.update", "allowed", p.username, f"{pname}/{name}")
    return _out(out, pname)


@router.post("/notebooks/{project}/{name}/rename")
def rename_notebook(project: str, name: str, body: RenameIn, p: Engineer, db: DB) -> dict[str, Any]:
    pname, pdir, name = _target(db, project, name)
    to = check_name(body.to)
    out = AgentClient().request("POST", f"/files/{pdir}/{name}/rename", json={"to": to})
    versions.move_notebook(db, resolve_project(db, project).id, name, to)
    db.commit()
    audit("notebook.rename", "allowed", p.username, f"{pname}/{name}", f"to {to}")
    return _out(out, pname)


@router.delete("/notebooks/{project}/{name}", status_code=204)
def delete_notebook(project: str, name: str, p: Engineer, db: DB) -> Response:
    pname, pdir, name = _target(db, project, name)
    _keep(db, resolve_project(db, project), name, "delete", p.username)
    AgentClient().request("DELETE", f"/files/{pdir}/{name}")
    audit("notebook.delete", "allowed", p.username, f"{pname}/{name}")
    return Response(status_code=204)


@router.get("/notebooks/{project}/{name}/versions")
def notebook_versions(project: str, name: str, p: Engineer, db: DB) -> list[dict[str, Any]]:
    """What the notebook was before each change, the latest first (ADR-0088). Also for a deleted notebook. The editor
    saves by itself, so everything done in one editor session is one change."""
    proj = resolve_project(db, project)
    name = check_name(name)
    now = _source(proj, name)
    out = versions.history(
        db, "notebook", versions.notebook_key(proj.id, name), None if now is None else {"source": now}
    )
    if now is None and not out:
        raise HTTPException(404, f"Notebook {name} not found in project {proj.name}")
    return [v for v in out if v["changes"]]


@router.post("/notebooks/{project}/{name}/versions/{version_id}/restore")
def restore_notebook(project: str, name: str, version_id: str, p: Engineer, db: DB) -> dict[str, Any]:
    """Make an earlier version the current one; what it replaces becomes a version too."""
    proj = resolve_project(db, project)
    name = check_name(name)
    v = versions.get(db, "notebook", versions.notebook_key(proj.id, name), version_id)
    if v is None:
        raise HTTPException(404, "Version not found")
    source, now = v.content["source"], _source(proj, name)
    if now == source:
        raise HTTPException(409, f"Notebook {name} already is this version")
    if now is not None:
        _keep(db, proj, name, "restore", p.username)
    path = f"/files/{project_dir(proj)}/{name}"
    out = AgentClient().request("POST" if now is None else "PUT", path, json={"source": source})
    audit("notebook.restore", "allowed", p.username, f"{proj.name}/{name}", f"version {version_id}")
    return _out(out, proj.name)


@router.get("/projects/{project}/deleted-notebooks")
def deleted_notebooks(project: str, p: Engineer, db: DB) -> list[dict[str, Any]]:
    """Deleted notebooks that can be restored, with the version to restore."""
    proj = resolve_project(db, project)
    prefix = versions.notebook_key(proj.id, "")
    files = AgentClient().request("GET", f"/files/{project_dir(proj)}")
    return [
        {
            "name": v.asset.removeprefix(prefix),
            "version_id": v.id,
            "deleted_by": v.changed_by,
            "deleted_at": v.changed_at,
        }
        for v in versions.deleted(db, "notebook", {prefix + f["name"] for f in files}, prefix)
    ]


@router.post("/notebooks/{project}/{name}/run")
async def run_notebook(project: str, name: str, p: SessionViewer, db: DB, body: RunIn | None = None) -> dict[str, Any]:
    """Execute the stored notebook headlessly in the notebook container, as the caller: the process gets a
    short-lived notebook token of the caller (role capped at engineer), so the API applies the caller's role
    to every SQL statement and catalog call the notebook makes."""
    s = get_settings()
    pname, pdir, name = _target(db, project, name)
    timeout = min((body.timeout_s if body else None) or s.notebook_run_timeout_s, 3600)
    token = issue_notebook_token(p, timeout + 60, "run")
    result = await run_in_threadpool(
        AgentClient().request,
        "POST",
        f"/run/{pdir}/{name}",
        timeout + 30,
        json={"token": token, "timeout_s": timeout},
    )
    audit(
        "notebook.run",
        "allowed" if result.get("ok") else "failed",
        p.username,
        f"{pname}/{name}",
        (result.get("error") or "")[:500] or None,
    )
    return {"project": pname, "name": name, "user": p.username, **result}


@router.post("/notebooks/{project}/{name}/session")
def open_editor(project: str, name: str, p: SessionEngineer, db: DB, response: Response) -> dict[str, Any]:
    """Start an editor session: sets the ``olh_nb`` cookie (HttpOnly, path ``/notebooks``) holding a notebook
    token of the caller and returns where to open the notebook on the notebook origin."""
    s = get_settings()
    pname, pdir, name = _target(db, project, name)
    # 404 for unknown notebooks. The editor saves by itself, so what it opens is kept (ADR-0088).
    _keep(db, resolve_project(db, project), name, "edit", p.username)
    token = issue_notebook_token(p, s.notebook_token_ttl_s, "edit")
    response.set_cookie(
        COOKIE,
        token,
        max_age=s.notebook_token_ttl_s,
        path=COOKIE_PATH,
        httponly=True,
        samesite="strict",
        secure=s.notebook_cookie_secure,
    )
    path = f"{COOKIE_PATH}/?file={quote(f'{pdir}/{name}.py', safe='/')}"
    audit("notebook.session", "allowed", p.username, f"{pname}/{name}")
    base = s.notebooks_public_url.rstrip("/") if s.notebooks_public_url else None
    return {
        "project": pname,
        "name": name,
        "path": path,
        "url": f"{base}{path}" if base else None,
        "port": s.notebooks_public_port,
        "expires_in": s.notebook_token_ttl_s,
    }
