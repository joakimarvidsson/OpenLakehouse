"""Approval requests from MCP write tools (ADR-0052).

An external agent connected with OAuth and the ``mcp:write`` scope may *request* a change; it never makes one. A
request is checked when it is made (the pipeline and its parameters, the table and its columns), stored as pending,
and shown to the person who connected the agent in the workspace (Assistant page). Only that person, signed in to
the workspace, can approve it; approval runs the change through the normal API route as them, with their current
role, so every existing check and audit applies. Requests expire after ``OLH_MCP_REQUEST_TTL_HOURS``.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import PROD, get_settings
from .db import ActionRequest
from .security import Principal

KINDS = ("pipeline_run", "table_docs")
WRITE_SCOPE = "mcp:write"
MAX_PENDING = 20  # per person, so a runaway agent cannot flood the approval list


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def enabled() -> bool:
    s = get_settings()
    return bool(s.mcp_enabled and s.mcp_write_tools)


def offered_to(p: Principal) -> bool:
    """Write tools are listed for people connected through OAuth (an approver exists), never for API tokens,
    session tokens or the workspace agent, which has its own proposals (ADR-0045)."""
    return enabled() and p.scope == "mcp"


def has_write_scope(p: Principal) -> bool:
    return WRITE_SCOPE in p.oauth_scopes


def _expire(db: Session, rows: list[ActionRequest]) -> None:
    now = _now()
    changed = False
    for r in rows:
        if r.status == "pending" and _aware(r.expires_at) < now:
            r.status, r.decided_at, changed = "expired", now, True
    if changed:
        db.commit()


def create(p: Principal, kind: str, payload: dict[str, Any], reason: str, db: Session) -> ActionRequest:
    if kind not in KINDS:
        raise ValueError(f"unknown request kind {kind!r}")
    pending = db.scalars(
        select(ActionRequest).where(ActionRequest.requester_id == p.id, ActionRequest.status == "pending")
    ).all()
    _expire(db, list(pending))
    if sum(1 for r in pending if r.status == "pending") >= MAX_PENDING:
        raise ValueError(f"{MAX_PENDING} requests are already waiting for approval; ask the user to review them")
    row = ActionRequest(
        requester_id=p.id,
        requester=p.username,
        client=(p.client or "connected app")[:200],
        kind=kind,
        payload=payload,
        reason=reason[:1000],
        status="pending",
        expires_at=_now() + timedelta(hours=get_settings().mcp_request_ttl_hours),
    )
    db.add(row)
    db.commit()
    return row


def view(row: ActionRequest) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "client": row.client,
        "requester": row.requester,
        "payload": row.payload,
        "reason": row.reason,
        "status": row.status,
        "created_at": row.created_at,
        "expires_at": row.expires_at,
        "decided_at": row.decided_at,
        "result": row.result,
    }


def list_for(user_id: str, db: Session, status: str | None = None, limit: int = 50) -> list[ActionRequest]:
    q = select(ActionRequest).where(ActionRequest.requester_id == user_id)
    rows = list(db.scalars(q.order_by(ActionRequest.created_at.desc()).limit(limit)).all())
    _expire(db, rows)
    return [r for r in rows if status is None or r.status == status]


def get_own(request_id: str, user_id: str, db: Session) -> ActionRequest:
    row = db.get(ActionRequest, request_id)
    if row is None or row.requester_id != user_id:
        raise LookupError("no such request")
    _expire(db, [row])
    return row


# --- checks when a request is made ------------------------------------------------------------------------------


def check_pipeline_run(pipeline: str, params: dict[str, Any]) -> dict[str, Any]:
    from .pipelines.runner import runner

    pl = runner().pipelines.get(pipeline)
    if pl is None:
        raise ValueError(f"unknown pipeline {pipeline!r}; call list_pipelines")
    try:
        pl.resolve_params(params)
    except (ValueError, TypeError) as e:
        raise ValueError(f"invalid params: {e}") from None
    return {"pipeline": pipeline, "params": params}


def check_table_docs(
    p: Principal, namespace: str, table: str, comment: str | None, columns: dict[str, str]
) -> dict[str, Any]:
    from .routers.catalog import principal_catalog
    from .routers.mcp import reader

    if comment is None and not columns:
        raise ValueError("give a comment, column descriptions or both")
    try:
        tbl = principal_catalog(reader(p), PROD, "read").load_table(f"{namespace}.{table}")
    except (NoSuchTableError, NoSuchNamespaceError):
        raise ValueError(f"table {namespace}.{table} not found") from None
    unknown = sorted(set(columns) - {f.name for f in tbl.schema().fields})
    if unknown:
        raise ValueError(f"unknown columns: {', '.join(unknown[:5])}")
    out: dict[str, Any] = {"namespace": namespace, "table": table, "columns": columns}
    if comment is not None:
        out["comment"] = comment
    return out


# --- approval ---------------------------------------------------------------------------------------------------


def approve(row: ActionRequest, p: Principal, db: Session) -> dict[str, Any]:
    """Run the request as ``p`` (the requester, signed in to the workspace) through the normal route."""
    if row.status != "pending":
        raise ValueError(f"request is {row.status}")
    if not p.has_role("engineer"):
        raise PermissionError("approving changes needs the engineer role")
    try:
        if row.kind == "pipeline_run":
            from .routers import pipelines as pipeline_routes

            run = pipeline_routes.start_run(
                row.payload["pipeline"], pipeline_routes.RunIn(params=row.payload.get("params") or {}), p, db
            )
            result: dict[str, Any] = {"run_id": run.id}
        else:
            from .routers import catalog as catalog_routes

            body = catalog_routes.DocsIn(comment=row.payload.get("comment"), columns=row.payload.get("columns") or {})
            catalog_routes.set_docs(row.payload["namespace"], row.payload["table"], body, p, PROD)
            result = {"table": f"{row.payload['namespace']}.{row.payload['table']}"}
        row.status = "approved"
    except HTTPException as e:
        row.status, result = "failed", {"error": str(e.detail)}
    row.result, row.decided_at = result, _now()
    db.commit()
    return result


def reject(row: ActionRequest, db: Session) -> None:
    if row.status != "pending":
        raise ValueError(f"request is {row.status}")
    row.status, row.decided_at = "rejected", _now()
    db.commit()
