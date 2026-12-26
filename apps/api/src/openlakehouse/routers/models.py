"""SQL models API (ADR-0026): per-project model CRUD, the compiled DAG, previews and builds.

Roles: viewer+ list/read models and the graph; analyst+ preview a model's compiled SELECT with their own read
access (like the SQL editor); engineer+ create/update/delete models and start builds (the ``sql_models``
pipeline writes tables with the pipeline identity). Every change is audited. A save is refused when the
project's models would no longer compile (unknown ref, cycle, non-SELECT, two models writing one table).
"""

from __future__ import annotations

from typing import Annotated, Any

import duckdb
from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from .. import transform as tf
from .. import versions
from ..db import PipelineRun, Project, SqlModel, get_db, utcnow
from ..lakehouse.catalog import access_for
from ..lakehouse.query import SqlRejected, query_service
from ..notebooks import resolve_project
from ..pipelines.runner import runner
from ..schemas import RunOut, run_out
from ..security import Analyst, Engineer, Viewer, audit

router = APIRouter(tags=["models"])
DB = Annotated[Session, Depends(get_db)]


class ModelIn(BaseModel):
    name: str = Field(min_length=1, max_length=63)
    namespace: str | None = Field(None, min_length=1, max_length=63)
    sql: str = Field(min_length=1, max_length=200_000)
    description: str = Field("", max_length=4000)
    tests: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    materialization: str = Field("table", max_length=16)
    unique_key: list[str] = Field(default_factory=list, max_length=8)


class ModelPatch(BaseModel):
    namespace: str | None = Field(None, min_length=1, max_length=63)
    sql: str | None = Field(None, min_length=1, max_length=200_000)
    description: str | None = Field(None, max_length=4000)
    tests: list[dict[str, Any]] | None = Field(None, max_length=50)
    materialization: str | None = Field(None, max_length=16)
    unique_key: list[str] | None = Field(None, max_length=8)
    # The SQL this change was based on (ADR-0061): the update is refused if someone changed the model meanwhile.
    expected_sql: str | None = Field(None, max_length=200_000)
    # Tests to add to the ones the model has now (ADR-0065); tests it already has are skipped.
    add_tests: list[dict[str, Any]] | None = Field(None, max_length=50)


class BuildIn(BaseModel):
    select: str = Field("", max_length=8000)
    dry_run: bool = False
    full_refresh: bool = False


class PreviewIn(BaseModel):
    limit: int = Field(100, ge=1, le=1000)


def _rows(db: Session, proj: Project) -> list[SqlModel]:
    return list(db.scalars(select(SqlModel).where(SqlModel.project_id == proj.id).order_by(SqlModel.name)))


def _out(row: SqlModel, proj: Project) -> dict[str, Any]:
    return {
        "id": row.id,
        "project": proj.name,
        "name": row.name,
        "namespace": row.namespace,
        "table": f"{row.namespace}.{row.name}",
        "sql": row.sql,
        "description": row.description,
        "tests": row.tests or [],
        "materialization": row.materialization or "table",
        "unique_key": row.unique_key or [],
        "depends_on": tf.refs(row.sql),
        "created_by": row.created_by,
        "created_at": row.created_at,
        "updated_by": row.updated_by,
        "updated_at": row.updated_at,
    }


def _get(db: Session, proj: Project, name: str) -> SqlModel:
    row = db.scalar(select(SqlModel).where(SqlModel.project_id == proj.id, SqlModel.name == name))
    if row is None:
        raise HTTPException(404, f"Model {name} not found in project {proj.name}")
    return row


def _check(defs: list[tf.ModelDef]) -> list[tf.PlannedModel]:
    try:
        return tf.plan(defs)
    except tf.ModelError as e:
        raise HTTPException(422, str(e)) from None


def _defs(rows: list[SqlModel], replace: SqlModel | None = None, drop: str | None = None) -> list[tf.ModelDef]:
    out = []
    for r in rows:
        if drop is not None and r.name == drop:
            continue
        out.append(tf.row_to_def(replace if replace is not None and r.id == replace.id else r))
    return out


def _tests(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        return [tf.DataTest.parse(t).as_dict() for t in raw]
    except tf.ModelError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/projects/{project}/models")
def list_models(project: str, p: Viewer, db: DB) -> list[dict[str, Any]]:
    proj = resolve_project(db, project)
    return [_out(r, proj) for r in _rows(db, proj)]


@router.post("/projects/{project}/models", status_code=201)
def create_model(project: str, body: ModelIn, p: Engineer, db: DB) -> dict[str, Any]:
    proj = resolve_project(db, project)
    try:
        name = tf.validate_name(body.name)
        namespace = tf.validate_namespace(body.namespace or tf.default_namespace(proj.name))
        materialization, unique_key = tf.validate_materialization(body.materialization, body.unique_key)
    except tf.ModelError as e:
        raise HTTPException(422, str(e)) from None
    row = SqlModel(
        project_id=proj.id,
        name=name,
        namespace=namespace,
        sql=body.sql,
        description=body.description,
        tests=_tests(body.tests),
        materialization=materialization,
        unique_key=list(unique_key),
        created_by=p.username,
    )
    existing = _rows(db, proj)
    if any(r.name == name for r in existing):
        raise HTTPException(409, f"Model {name} already exists in project {proj.name}")
    _check([*_defs(existing), tf.row_to_def(row)])
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, f"Model {name} already exists in project {proj.name}") from None
    audit("model.create", "allowed", p.username, f"{proj.name}/{name}", f"table {row.namespace}.{row.name}")
    return _out(row, proj)


@router.get("/projects/{project}/models/{name}")
def get_model(project: str, name: str, p: Viewer, db: DB) -> dict[str, Any]:
    proj = resolve_project(db, project)
    return _out(_get(db, proj, name), proj)


@router.put("/projects/{project}/models/{name}")
def update_model(project: str, name: str, body: ModelPatch, p: Engineer, db: DB) -> dict[str, Any]:
    proj = resolve_project(db, project)
    row = _get(db, proj, name)
    before = versions.model_content(row)
    if body.expected_sql is not None and body.expected_sql != row.sql:
        raise HTTPException(409, f"Model {name} was changed since this edit was drafted; ask for a new draft")
    if body.namespace is not None:
        try:
            row.namespace = tf.validate_namespace(body.namespace)
        except tf.ModelError as e:
            raise HTTPException(422, str(e)) from None
    if body.sql is not None:
        row.sql = body.sql
    if body.description is not None:
        row.description = body.description
    if body.tests is not None:
        row.tests = _tests(body.tests)
    if body.add_tests:
        have = _tests(row.tests or [])
        row.tests = [*have, *(t for t in _tests(body.add_tests) if t not in have)]
        if len(row.tests) > 50:
            db.rollback()
            raise HTTPException(422, "A model can have at most 50 tests")
    if body.materialization is not None or body.unique_key is not None:
        mat = body.materialization if body.materialization is not None else row.materialization
        keys = body.unique_key if body.unique_key is not None else (row.unique_key or [])
        if body.materialization == "table" and body.unique_key is None:
            keys = []
        try:
            mat, keys_t = tf.validate_materialization(mat, keys)
        except tf.ModelError as e:
            db.rollback()
            raise HTTPException(422, str(e)) from None
        row.materialization, row.unique_key = mat, list(keys_t)
    try:
        _check(_defs(_rows(db, proj), replace=row))
    except HTTPException:
        db.rollback()
        raise
    if versions.model_content(row) != before:
        versions.keep_model(db, before, row, "update", p.username)
    row.updated_by, row.updated_at = p.username, utcnow()
    db.commit()
    audit("model.update", "allowed", p.username, f"{proj.name}/{name}")
    return _out(row, proj)


@router.delete("/projects/{project}/models/{name}", status_code=204)
def delete_model(project: str, name: str, p: Engineer, db: DB) -> Response:
    proj = resolve_project(db, project)
    row = _get(db, proj, name)
    dependents = [r.name for r in _rows(db, proj) if r.name != name and name in tf.refs(r.sql)]
    if dependents:
        raise HTTPException(409, f"Model {name} is referenced by {', '.join(sorted(dependents))}")
    versions.keep_model(db, versions.model_content(row), row, "delete", p.username)
    db.delete(row)
    db.commit()
    audit("model.delete", "allowed", p.username, f"{proj.name}/{name}", "the Iceberg table is kept")
    return Response(status_code=204)


@router.get("/projects/{project}/models/{name}/versions")
def model_versions(project: str, name: str, p: Engineer, db: DB) -> list[dict[str, Any]]:
    """What the model was before each change, the latest first (ADR-0084). Also for a deleted model."""
    proj = resolve_project(db, project)
    row = db.scalar(select(SqlModel).where(SqlModel.project_id == proj.id, SqlModel.name == name))
    out = versions.history(db, "model", versions.model_key(proj.id, name), versions.model_content(row) if row else None)
    if row is None and not out:
        raise HTTPException(404, f"Model {name} not found in project {proj.name}")
    return out


@router.post("/projects/{project}/models/{name}/versions/{version_id}/restore")
def restore_model(project: str, name: str, version_id: str, p: Engineer, db: DB) -> dict[str, Any]:
    """Make an earlier version the current one; what it replaces becomes a version too. The table is not rebuilt."""
    proj = resolve_project(db, project)
    v = versions.get(db, "model", versions.model_key(proj.id, name), version_id)
    if v is None:
        raise HTTPException(404, "Version not found")
    want = {**v.content, "tests": _tests(v.content["tests"])}
    rows = _rows(db, proj)
    row = next((r for r in rows if r.name == name), None)
    before = versions.model_content(row) if row else None
    if before == want:
        raise HTTPException(409, f"Model {name} already is this version")
    if row is None:
        row = SqlModel(project_id=proj.id, created_by=p.username, **want)
        _check([*_defs(rows), tf.row_to_def(row)])
        db.add(row)
    else:
        for k, value in want.items():
            setattr(row, k, value)
        try:
            _check(_defs(rows, replace=row))
        except HTTPException:
            db.rollback()
            raise
        assert before is not None
        versions.keep_model(db, before, row, "restore", p.username)
        row.updated_by, row.updated_at = p.username, utcnow()
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, f"Model {name} already exists in project {proj.name}") from None
    audit("model.restore", "allowed", p.username, f"{proj.name}/{name}", f"version {version_id}")
    return _out(row, proj)


@router.get("/projects/{project}/deleted-models")
def deleted_models(project: str, p: Engineer, db: DB) -> list[dict[str, Any]]:
    """Deleted models that can be restored, with the version to restore."""
    proj = resolve_project(db, project)
    prefix = versions.model_key(proj.id, "")
    gone = versions.deleted(db, "model", {prefix + r.name for r in _rows(db, proj)}, prefix)
    return [
        {
            "name": v.content["name"],
            "version_id": v.id,
            "deleted_by": v.changed_by,
            "deleted_at": v.changed_at,
        }
        for v in gone
    ]


@router.get("/projects/{project}/models-graph")
def graph(project: str, p: Viewer, db: DB) -> dict[str, Any]:
    """The compiled DAG in build order. Invalid graphs (only possible after manual DB edits) return 422."""
    proj = resolve_project(db, project)
    planned = _check(_defs(_rows(db, proj)))
    return {
        "project": proj.name,
        "order": [x.model.name for x in planned],
        "models": [
            {
                "name": x.model.name,
                "table": x.model.table,
                "depends_on": x.depends_on,
                "sources": x.sources,
                "compiled_sql": x.compiled,
                "compiled_incremental_sql": x.compiled_incremental,
                "materialization": x.model.materialization,
                "unique_key": list(x.model.unique_key),
                "tests": [t.label for t in x.model.tests],
            }
            for x in planned
        ],
    }


@router.post("/projects/{project}/models/{name}/preview")
async def preview(project: str, name: str, body: PreviewIn, p: Analyst, db: DB) -> dict[str, Any]:
    """Run the model's compiled SELECT with the caller's own access (nothing is written)."""
    proj = resolve_project(db, project)
    _get(db, proj, name)
    planned = {x.model.name: x for x in _check(_defs(_rows(db, proj)))}
    compiled = planned[name].compiled
    try:
        res = await run_in_threadpool(
            query_service().execute, compiled, access_for(p), body.limit, None, None, None, "prod", p
        )
    except SqlRejected as e:
        raise HTTPException(400, str(e)) from None
    except TimeoutError as e:
        raise HTTPException(408, str(e)) from None
    except duckdb.Error as e:
        raise HTTPException(400, str(e).split("\n\nLINE")[0][:2000]) from None
    return {
        "compiled_sql": compiled,
        "columns": res.columns,
        "rows": res.rows,
        "row_count": res.row_count,
        "truncated": res.truncated,
        "elapsed_ms": res.elapsed_ms,
    }


@router.post("/projects/{project}/models/build", response_model=RunOut, status_code=202)
def build(project: str, body: BuildIn, p: Engineer, db: DB) -> RunOut:
    proj = resolve_project(db, project)
    planned = _check(_defs(_rows(db, proj)))
    if not planned:
        raise HTTPException(422, f"Project {proj.name} has no models")
    if body.select:
        try:
            tf.plan(_defs(_rows(db, proj)), body.select)
        except tf.ModelError as e:
            raise HTTPException(422, str(e)) from None
    params = {"project": proj.id, "select": body.select, "dry_run": body.dry_run, "full_refresh": body.full_refresh}
    try:
        run_id = runner().submit("sql_models", params, p.username)
    except KeyError:
        raise HTTPException(503, "The sql_models pipeline is not installed") from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    audit(
        "model.build",
        "allowed",
        p.username,
        proj.name,
        f"run {run_id} select={body.select!r} dry_run={body.dry_run} full_refresh={body.full_refresh}",
    )
    run = db.scalar(select(PipelineRun).options(selectinload(PipelineRun.steps)).where(PipelineRun.id == run_id))
    assert run is not None
    return run_out(run)
