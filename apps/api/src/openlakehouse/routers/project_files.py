"""Projects as files (ADR-0087): export to and import from a folder, for example a Git checkout.

An import only creates and changes; what is in the workspace but not in the files is listed and left alone. Everything
it replaces is kept as an earlier version (ADR-0084), and either all of it is saved or nothing.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .. import dashboards as dash
from .. import project_files as pf
from .. import transform as tf
from .. import versions
from ..config import get_settings
from ..db import Dashboard, Project, SqlModel, get_db, new_id, utcnow
from ..lakehouse.query import SqlRejected
from ..notebooks import AgentClient, project_dir, resolve_project
from ..security import Analyst, Engineer, Principal, audit
from .dashboards import DashboardIn, WidgetIn, set_content
from .models import ModelIn, _check, _rows, _tests

log = logging.getLogger(__name__)
router = APIRouter(tags=["projects"])
DB = Annotated[Session, Depends(get_db)]


class ImportIn(BaseModel):
    files: dict[str, str] = Field(description="Text of each file by its path in the folder", max_length=pf.MAX_FILES)
    dry_run: bool = Field(True, description="Only say what would change")
    # The ``state`` that a dry run answered with: refused when somebody changed the project since.
    expected_state: str | None = Field(None, max_length=64)


def _dashboards(db: Session, proj: Project) -> list[Dashboard]:
    q = select(Dashboard).where(Dashboard.project.in_([proj.name, proj.id])).options(selectinload(Dashboard.widgets))
    return list(db.scalars(q.order_by(Dashboard.name, Dashboard.created_at, Dashboard.id)))


def _content(db: Session, d: Dashboard) -> dict[str, Any]:
    """A dashboard as in the files: with the SQL of a saved query in place of its id. Metrics stay names."""
    out = versions.dashboard_content(d)
    for w, row in zip(out["widgets"], sorted(d.widgets, key=lambda w: w.position_index), strict=True):
        if row.metric:  # its definition is not part of the project
            continue
        try:
            w["sql"] = dash.widget_sql(row, db)
        except SqlRejected as e:
            raise HTTPException(409, f"Dashboard {d.name!r}, widget {row.title!r}: {e}") from None
    return out


def _notebooks(proj: Project) -> dict[str, dict[str, Any]]:
    """The notebooks by name. An unreachable notebook server is an error: they would seem to be deleted otherwise."""
    if not get_settings().notebooks_agent_url:
        return {}
    agent, folder = AgentClient(), project_dir(proj)
    names = [f["name"] for f in agent.request("GET", f"/files/{folder}")]
    return {n: agent.request("GET", f"/files/{folder}/{n}") for n in names}


def _files(db: Session, proj: Project) -> dict[str, str]:
    own = tf.default_namespace(proj.name)
    models = [versions.model_content(m) for m in _rows(db, proj)]
    for m in models:
        m["namespace"] = None if m["namespace"] == own else m["namespace"]
    return pf.to_files(
        proj.name,
        models,
        [_content(db, d) for d in _dashboards(db, proj)],
        {n: f["source"] for n, f in _notebooks(proj).items()},
    )


def _state(files: dict[str, str]) -> str:
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


@router.get("/projects/{project}/files")
def project_files(project: str, p: Analyst, db: DB) -> dict[str, Any]:
    """The SQL models, dashboards and notebooks of a project as text files, by path. Not for
    viewers: they cannot read saved queries, whose SQL is in the files of the widgets that use them."""
    proj = resolve_project(db, project)
    files = _files(db, proj)
    return {"project": proj.name, "state": _state(files), "files": files}


@router.get("/projects/{project}/files.zip")
def project_zip(project: str, p: Analyst, db: DB) -> Response:
    """The same files as one zip file. Equal projects give equal bytes."""
    proj = resolve_project(db, project)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, body in _files(db, proj).items():
            z.writestr(zipfile.ZipInfo(path, (2026, 1, 1, 0, 0, 0)), body, zipfile.ZIP_DEFLATED)
    name = f"{pf.slug(proj.name)}.zip"
    return Response(
        buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'}
    )


def _model(name: str, given: dict[str, Any], row: SqlModel | None, proj: Project) -> dict[str, Any]:
    """The checked content of a model: what the files say, else what it is now, else the default."""
    now = versions.model_content(row) if row else {}
    want = ModelIn.model_validate({**now, **given, "name": name})
    try:
        mat, keys = tf.validate_materialization(want.materialization, want.unique_key)
        return {
            "name": tf.validate_name(name),
            "namespace": tf.validate_namespace(want.namespace or tf.default_namespace(proj.name)),
            "sql": now["sql"] if row and pf.text(now["sql"]) == want.sql else want.sql,
            "description": want.description,
            "tests": _tests(want.tests),
            "materialization": mat,
            "unique_key": list(keys),
        }
    except tf.ModelError as e:
        raise HTTPException(422, str(e)) from None


def _board(db: Session, given: dict[str, Any], row: Dashboard | None, proj: Project, p: Principal) -> dict[str, Any]:
    """The content of a dashboard for ``set_content``. Widgets are recognized by their title, so that an unchanged one
    keeps its id, its saved query and its results."""
    checked = DashboardIn.model_validate({**given, "project": proj.name})
    base = versions.dashboard_content(row) if row else {"template": None, "created_by": p.username, "widgets": []}
    shown = _content(db, row)["widgets"] if row else []
    left = list(zip(base["widgets"], shown, strict=True))
    widgets = []
    for i, w in enumerate(checked.widgets):
        new = {**WidgetIn.model_dump(w, mode="json"), "position_index": i}
        if new["metric"] is None:
            del new["metric"]
        same = next((x for x in left if x[0]["title"] == w.title), None)
        if same is None:
            widgets.append({**new, "id": new_id()})
            continue
        left.remove(same)
        old, seen = same
        source = {"sql": w.sql, "saved_query_id": None}
        if w.sql and seen["sql"] and pf.text(seen["sql"]) == w.sql:
            source = {k: old[k] for k in source}
        widgets.append({**new, **source, "id": old["id"]})
    cron = " ".join(checked.refresh_cron.split()) if checked.refresh_cron else None
    return {
        **{k: base[k] for k in ("template", "created_by")},
        "name": checked.name,
        "project": row.project if row else proj.name,
        "description": checked.description,
        "layout": checked.layout,
        "parameters": [x.model_dump(mode="json") for x in checked.parameters],
        "cache_ttl_s": checked.cache_ttl_s,
        "refresh_cron": cron,
        "refresh_timezone": checked.refresh_timezone,
        "widgets": widgets,
    }


def _same_board(db: Session, d: Dashboard, want: dict[str, Any]) -> bool:
    """Positions in the list are not compared by number: deleting a widget leaves a gap in them."""
    now = versions.dashboard_content(d)
    for c in (now, want := {**want, "widgets": [dict(w) for w in want["widgets"]]}):
        for i, w in enumerate(c["widgets"]):
            w["position_index"] = i
    return now == want


@router.post("/projects/{project}/files")
def import_files(project: str, body: ImportIn, p: Engineer, db: DB) -> dict[str, Any]:
    """Make the SQL models, dashboards and notebooks of a project what the files say. A dry run (the
    default) only lists what would change. Tables are not built and notebooks do not run."""
    proj = resolve_project(db, project)
    state = _state(_files(db, proj))
    if body.expected_state is not None and body.expected_state != state:
        raise HTTPException(409, "The project was changed since you looked at the changes; look at them again")
    try:
        want = pf.parse(body.files)
    except pf.FilesError as e:
        raise HTTPException(422, str(e)) from None
    changes: list[dict[str, Any]] = []

    def add(kind: str, name: str, action: str, parts: list[str] | None = None) -> None:
        changes.append({"kind": kind, "name": name, "action": action, "changes": parts or []})

    try:
        _import_models(db, proj, want, p, add)
        _import_dashboards(db, proj, want, p, add)
        sources = _import_notebooks(db, proj, want, p, add)
    except ValidationError as e:
        db.rollback()
        err = e.errors()[0]
        raise HTTPException(422, f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}") from None
    except HTTPException:
        db.rollback()
        raise
    changed = [c for c in changes if c["action"] in ("create", "update")]
    if body.dry_run or not changed:
        db.rollback()
    else:
        with _written(proj, sources):
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                raise HTTPException(409, "The project was changed at the same time; try again") from None
        names = ", ".join(f"{c['action']} {c['kind']} {c['name']}" for c in changed)
        audit("project.import", "allowed", p.username, proj.name, names[:500])
        state = _state(_files(db, proj))
    return {
        "project": proj.name,
        "applied": bool(changed) and not body.dry_run,
        "state": state,
        "changes": changes,
        "ignored": want.ignored[:100],
    }


def _import_notebooks(
    db: Session, proj: Project, want: pf.ProjectFiles, p: Principal, add: Any
) -> dict[str, tuple[str | None, str]]:
    """What to write once everything is checked: the source now, None for a new notebook, and the source to write."""
    if want.notebooks:
        AgentClient()  # says so when there is no notebook server
    now, out = _notebooks(proj), {}
    for name, code in want.notebooks.items():
        old = now.pop(name, None)
        if old is not None and pf.source(old["source"]) == code:
            add("notebook", name, "unchanged")
            continue
        out[name] = (old["source"] if old else None, code)
        if old:
            versions.keep_notebook(db, proj.id, name, old["source"], old["modified"], "update", p.username)
        add("notebook", name, "update" if old else "create", ["source"] if old else None)
    for name in sorted(now):
        add("notebook", name, "only_here")
    return out


@contextmanager
def _written(proj: Project, sources: dict[str, tuple[str | None, str]]) -> Iterator[None]:
    """Write notebooks around the commit of everything else, and take them back when either fails."""
    agent, folder, done = AgentClient() if sources else None, project_dir(proj), []
    try:
        for name, (old, code) in sources.items():
            agent.request("POST" if old is None else "PUT", f"/files/{folder}/{name}", json={"source": code})
            done.append(name)
        yield
    except BaseException:
        for name in done:
            old = sources[name][0]
            try:
                if old is None:
                    agent.request("DELETE", f"/files/{folder}/{name}")
                else:
                    agent.request("PUT", f"/files/{folder}/{name}", json={"source": old})
            except HTTPException as e:
                log.error("notebook %s/%s could not be put back after a failed import: %s", folder, name, e.detail)
        raise


def _import_models(db: Session, proj: Project, want: pf.ProjectFiles, p: Principal, add: Any) -> None:
    rows = {m.name: m for m in _rows(db, proj)}
    for name, given in want.models.items():
        row = rows.get(name)
        try:
            content = _model(name, given, row, proj)
        except HTTPException as e:
            raise HTTPException(e.status_code, f"models/{name}: {e.detail}") from None
        if row is None:
            rows[name] = SqlModel(project_id=proj.id, created_by=p.username, **content)
            db.add(rows[name])
            add("model", name, "create")
            continue
        before = versions.model_content(row)
        if before == content:
            add("model", name, "unchanged")
            continue
        for k, v in content.items():
            setattr(row, k, v)
        versions.keep_model(db, before, row, "update", p.username)
        row.updated_by, row.updated_at = p.username, utcnow()
        add("model", name, "update", versions.changes(before, content))
    for name in sorted(set(rows) - set(want.models)):
        add("model", name, "only_here")
    _check([tf.row_to_def(m) for m in rows.values()])


def _import_dashboards(db: Session, proj: Project, want: pf.ProjectFiles, p: Principal, add: Any) -> None:
    rows: dict[str, list[Dashboard]] = {}
    for d in _dashboards(db, proj):
        rows.setdefault(d.name, []).append(d)
    for given in want.dashboards:
        name = given["name"]
        found = rows.pop(name, [])
        if len(found) > 1:
            raise HTTPException(
                409, f"The project has {len(found)} dashboards named {name!r}; rename one of them first"
            )
        row = found[0] if found else None
        try:
            content = _board(db, given, row, proj, p)
            if row is not None and _same_board(db, row, content):
                add("dashboard", name, "unchanged")
                continue
            before = versions.dashboard_content(row) if row else None
            row = row or Dashboard(id=new_id())
            set_content(db, row, content, p)
        except HTTPException as e:
            raise HTTPException(e.status_code, f"Dashboard {name!r}: {e.detail}") from None
        except dash.DashboardError as e:
            raise HTTPException(422, f"Dashboard {name!r}: {e}") from None
        if before is not None:
            versions.keep_dashboard(db, before, row, "update", p.username)
        row.updated_at = utcnow()
        add("dashboard", name, "update" if before else "create", versions.changes(before, content) if before else None)
    for name in sorted(rows):
        add("dashboard", name, "only_here")
