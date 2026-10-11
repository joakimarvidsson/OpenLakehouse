"""Connections registry (ADR-0016): external sources for the ingestion connectors.

Secrets are write-only: they are accepted on create/update, stored Fernet-encrypted and never
returned (responses carry ``has_secret``). Audit records name the connection and the changed
fields, never values of the secret.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..connections import (
    KINDS,
    NAME_RE,
    ConnectionConfigError,
    from_row,
    secret_required,
    test_connection,
    validate_config,
)
from ..db import Connection, Schedule, get_db, utcnow
from ..security import Engineer, Viewer, audit, encrypt_secret

router = APIRouter(prefix="/connections", tags=["connections"])

MAX_SECRET = 8192


class ConnectionIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    kind: str
    description: str = Field("", max_length=2000)
    config: dict[str, Any] = Field(default_factory=dict)
    secret: str | None = Field(None, min_length=1, max_length=MAX_SECRET, description="Write-only")


class ConnectionPatch(BaseModel):
    description: str | None = Field(None, max_length=2000)
    config: dict[str, Any] | None = None
    secret: str | None = Field(None, min_length=1, max_length=MAX_SECRET, description="Write-only; replaces it")
    clear_secret: bool = False


class ConnectionOut(BaseModel):
    id: str
    name: str
    kind: str
    description: str
    config: dict[str, Any]
    has_secret: bool
    created_by: str
    created_at: datetime
    updated_at: datetime


class TestResult(BaseModel):
    ok: bool
    message: str
    elapsed_ms: int


def _out(c: Connection) -> ConnectionOut:
    return ConnectionOut(
        id=c.id,
        name=c.name,
        kind=c.kind,
        description=c.description or "",
        config=c.config,
        has_secret=bool(c.secret_encrypted),
        created_by=c.created_by,
        created_at=c.created_at,
        updated_at=c.updated_at,
    )


def _get(db: Session, connection_id: str) -> Connection:
    c = db.get(Connection, connection_id)
    if c is None:
        raise HTTPException(404, "Connection not found")
    return c


def _validated(kind: str, config: dict[str, Any], has_secret: bool) -> dict[str, Any]:
    try:
        cfg = validate_config(kind, config)
    except ConnectionConfigError as e:
        raise HTTPException(422, str(e)) from None
    if secret_required(kind, cfg) and not has_secret:
        raise HTTPException(422, f"A secret is required for this {kind} connection")
    return cfg


@router.get("", response_model=list[ConnectionOut])
def list_connections(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> list[ConnectionOut]:
    return [_out(c) for c in db.scalars(select(Connection).order_by(Connection.name))]


@router.post("", response_model=ConnectionOut, status_code=201)
def create_connection(body: ConnectionIn, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> ConnectionOut:
    if not NAME_RE.fullmatch(body.name):
        raise HTTPException(422, "name must match ^[a-z][a-z0-9_-]{0,63}$")
    if body.kind not in KINDS:
        raise HTTPException(422, f"kind must be one of {list(KINDS)}")
    cfg = _validated(body.kind, body.config, body.secret is not None)
    if db.scalar(select(Connection.id).where(Connection.name == body.name)):
        raise HTTPException(409, f"Connection {body.name!r} already exists")
    c = Connection(
        name=body.name,
        kind=body.kind,
        description=body.description,
        config=cfg,
        secret_encrypted=encrypt_secret(body.secret) if body.secret else None,
        created_by=p.username,
    )
    db.add(c)
    db.commit()
    audit("connection.create", "allowed", p.username, body.name, f"kind={body.kind} has_secret={bool(body.secret)}")
    return _out(c)


@router.get("/{connection_id}", response_model=ConnectionOut)
def get_connection(connection_id: str, p: Viewer, db: Annotated[Session, Depends(get_db)]) -> ConnectionOut:
    return _out(_get(db, connection_id))


@router.patch("/{connection_id}", response_model=ConnectionOut)
def update_connection(
    connection_id: str, body: ConnectionPatch, p: Engineer, db: Annotated[Session, Depends(get_db)]
) -> ConnectionOut:
    c = _get(db, connection_id)
    if body.secret is not None and body.clear_secret:
        raise HTTPException(422, "Use either secret or clear_secret")
    has_secret = (bool(c.secret_encrypted) or body.secret is not None) and not body.clear_secret
    cfg = _validated(c.kind, body.config if body.config is not None else c.config, has_secret)
    changed = []
    if body.config is not None:
        c.config = cfg
        changed.append("config")
    if body.description is not None:
        c.description = body.description
        changed.append("description")
    if body.secret is not None:
        c.secret_encrypted = encrypt_secret(body.secret)
        changed.append("secret")
    if body.clear_secret:
        c.secret_encrypted = None
        changed.append("secret(cleared)")
    c.updated_at = utcnow()
    db.commit()
    audit("connection.update", "allowed", p.username, c.name, f"changed={changed}")
    return _out(c)


@router.delete("/{connection_id}", status_code=204)
def delete_connection(connection_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> None:
    c = _get(db, connection_id)
    users = [s.name for s in db.scalars(select(Schedule)) if (s.params or {}).get("connection") == c.name]
    if users:
        raise HTTPException(409, f"Connection is used by schedules {users}; change or delete them first")
    name = c.name
    db.delete(c)
    db.commit()
    audit("connection.delete", "allowed", p.username, name, None)


@router.post("/{connection_id}/test", response_model=TestResult)
def run_connection_test(connection_id: str, p: Engineer, db: Annotated[Session, Depends(get_db)]) -> TestResult:
    """Connect to the source with the stored credentials. Errors are returned (redacted), not raised."""
    c = _get(db, connection_id)
    res = test_connection(from_row(c))
    audit("connection.test", "allowed", p.username, c.name, f"ok={res['ok']}")
    return TestResult(**res)
