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
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import PROD, get_settings
from .db import ActionRequest, ActionRule, MetricDef
from .security import Principal

KINDS = (
    "pipeline_run",
    "table_docs",
    "schedule",
    "model_tests",
    "sql_model",
    "model_edit",
    "dashboard",
    "project_files",
    "table_columns",
    "metric",
)
WRITE_SCOPE = "mcp:write"
MAX_PENDING = 20  # per person, so a runaway agent cannot flood the approval list
RULE_KINDS = ("pipeline_run",)  # kinds an "always allow" rule may cover (ADR-0056)
RULE_PER_HOUR = 6  # auto-approvals per rule per hour; more wait for the person as usual
MAX_RULES = 20  # per person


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
        grant_id=p.grant_id or None,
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
    if status == "expired":  # one that nobody looked at since is still stored as pending
        q = q.where(ActionRequest.status.in_(["expired", "pending"]))
    elif status is not None:
        q = q.where(ActionRequest.status == status)
    rows = list(db.scalars(q.order_by(ActionRequest.created_at.desc()).limit(limit)).all())
    _expire(db, rows)
    return [r for r in rows if status is None or r.status == status]


def waiting(user_id: str, db: Session) -> int:
    """How many requests wait for this person, without loading what they contain."""
    return db.scalar(
        select(func.count())
        .select_from(ActionRequest)
        .where(
            ActionRequest.requester_id == user_id,
            ActionRequest.status == "pending",
            ActionRequest.expires_at >= _now(),
        )
    )


def get_own(request_id: str, user_id: str, db: Session) -> ActionRequest:
    row = db.get(ActionRequest, request_id)
    if row is None or row.requester_id != user_id:
        raise LookupError("no such request")
    _expire(db, [row])
    return row


# --- checks when a request is made ------------------------------------------------------------------------------


def check_params(pipeline: str, params: dict[str, Any]) -> None:
    from .pipelines.runner import runner

    pl = runner().pipelines.get(pipeline)
    if pl is None:
        raise ValueError(f"unknown pipeline {pipeline!r}; call list_pipelines")
    try:
        pl.resolve_params(params)
    except (ValueError, TypeError) as e:
        raise ValueError(f"invalid params: {e}") from None


def check_pipeline_run(pipeline: str, params: dict[str, Any]) -> dict[str, Any]:
    check_params(pipeline, params)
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


def check_table_columns(
    p: Principal, namespace: str, table: str, changes: list[dict[str, Any]], db: Session
) -> dict[str, Any]:
    """A change of columns (ADR-0094), with what reads and writes them now, for the person who decides."""
    from pydantic import ValidationError

    from .routers import catalog as catalog_routes
    from .routers.mcp import reader

    seen = reader(p)
    try:
        now = catalog_routes.column_history(namespace, table, seen, PROD, db)["schema_id"]
        body = catalog_routes.ColumnsIn.model_validate({"changes": changes, "schema_id": now})
        effect = catalog_routes.columns_effect(namespace, table, body, seen, PROD, db)
    except ValidationError as e:
        first = e.errors()[0]
        raise ValueError(f"invalid change: {'.'.join(str(x) for x in first['loc'])}: {first['msg']}") from None
    except HTTPException as e:
        raise _http_to_value(e) from None
    asked = [c.model_dump(exclude_none=True) for c in body.changes]
    return {"namespace": namespace, "table": table, "changes": asked, "schema_id": now, **effect}


def check_metric(p: Principal, given: dict[str, Any], db: Session) -> dict[str, Any]:
    """A new metric, or a change of the one with this name (ADR-0096), with what it was for the person who decides."""
    from pydantic import ValidationError

    from . import metric_defs
    from .routers import metric_definitions as metric_routes
    from .routers.mcp import reader

    name = str(given["name"]).strip().lower()
    row = db.scalar(select(MetricDef).where(MetricDef.name == name))
    before = metric_defs.content(row) if row else None
    try:
        body = metric_defs.MetricIn.model_validate({**(before or {}), **given, "name": name})
        after = metric_routes.checked(body, reader(p)).model_dump()
    except ValidationError as e:
        raise ValueError(metric_defs.wrong(e, name, db.scalars(select(MetricDef.name)).all())) from None
    except HTTPException as e:
        raise _http_to_value(e) from None
    if before is None:
        rows = db.scalars(select(MetricDef).order_by(MetricDef.name))
        metric_defs.refuse_copy(metric_defs.MetricIn(**after), [metric_defs.definition(r) for r in rows])
    if after == before:
        raise ValueError(f"{name} already is defined like this")
    shown = metric_routes.boards(db).get(name, {})
    return {"metric": after, "before": before, "dashboards": [d["name"] for d in shown.values()]}


def _http_to_value(e: HTTPException) -> ValueError:
    return ValueError(str(e.detail))


def check_schedule(
    name: str, pipeline: str, cron: str, timezone: str, params: dict[str, Any], db: Session
) -> dict[str, Any]:
    """A new cron schedule (ADR-0054): the same checks ``POST /schedules`` makes, without creating it."""
    from pydantic import ValidationError

    from .db import Schedule
    from .routers import orchestration

    try:
        body = orchestration.ScheduleIn(name=name, pipeline=pipeline, cron=cron, timezone=timezone, params=params)
    except ValidationError as e:
        raise ValueError(f"invalid schedule: {e.errors()[0]['loc'][-1]}: {e.errors()[0]['msg']}") from None
    try:
        nxt = orchestration._check_cron(body.cron or "", body.timezone)
    except HTTPException as e:
        raise _http_to_value(e) from None
    check_params(body.pipeline, body.params)
    if db.scalar(select(Schedule.id).where(Schedule.name == body.name)):
        raise ValueError(f"a schedule named {body.name!r} already exists")
    return {
        "name": body.name,
        "pipeline": body.pipeline,
        "cron": " ".join((body.cron or "").split()),
        "timezone": body.timezone,
        "params": body.params,
        "next_run_at": nxt.isoformat(),
    }


def check_file_trigger(name: str, pipeline: str, path: str, params: dict[str, Any]) -> dict[str, Any]:
    """A new schedule that runs once per new file (ADR-0102): the checks of ``POST /schedules``, without creating it."""
    from .routers import orchestration

    try:
        watch_path = orchestration._check_watch_path(pipeline, path, params)
    except HTTPException as e:
        raise _http_to_value(e) from None
    given = {"cron": "", "timezone": "UTC", "next_run_at": None}
    return {"name": name, "pipeline": pipeline, "watch_path": watch_path, "params": params, **given}


def _test_key(t: dict[str, Any]) -> str:
    """Compare tests by their normalised form, so ``warn_only: false`` and a missing ``warn_only`` are the same."""
    import json

    from . import transform as tf

    try:
        t = tf.DataTest.parse(t).as_dict()
    except tf.ModelError:
        pass
    return json.dumps(t, sort_keys=True)


def new_tests(
    model: str, columns: list[str] | None, existing: list[dict[str, Any]], tests: list[Any]
) -> list[dict[str, Any]]:
    """The tests to add to ``model``: each parses, names an output column, and is not there yet."""
    from . import transform as tf

    if not tests:
        raise ValueError("give at least one test")
    seen = {_test_key(t) for t in existing}
    new: list[dict[str, Any]] = []
    for raw in tests:
        try:
            t = tf.DataTest.parse(raw)
        except tf.ModelError as e:
            raise ValueError(f"invalid test {raw!r}: {e}") from None
        if columns is not None and t.column is not None and t.column not in columns:
            raise ValueError(f"{t.column!r} is not an output column of {model} ({', '.join(columns[:20])})")
        key = _test_key(t.as_dict())
        if key not in seen:
            seen.add(key)
            new.append(t.as_dict())
    if not new:
        raise ValueError("the model already has all of these tests")
    if len(existing) + len(new) > 50:
        raise ValueError("a model can have at most 50 tests")
    return new


def check_model_tests(project: str, model: str, tests: list[dict[str, Any]], db: Session) -> dict[str, Any]:
    """Data tests to add to a SQL model (ADR-0054): each parses, names an output column, and is new."""
    from . import suggest_tests
    from .db import SqlModel
    from .notebooks import resolve_project

    try:
        proj = resolve_project(db, project)
    except HTTPException:
        raise ValueError(f"project {project!r} not found; call list_models") from None
    row = db.scalar(select(SqlModel).where(SqlModel.project_id == proj.id, SqlModel.name == model))
    if row is None:
        raise ValueError(f"model {model!r} not found in project {proj.name}; call list_models")
    new = new_tests(model, suggest_tests.output_columns(row.sql), row.tests or [], tests)
    return {"project": proj.name, "model": row.name, "table": f"{row.namespace}.{row.name}", "tests": new}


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
        elif row.kind == "schedule":
            from .routers import orchestration

            pl = row.payload
            body = orchestration.ScheduleIn(
                name=pl["name"], pipeline=pl["pipeline"], cron=pl["cron"], timezone=pl["timezone"], params=pl["params"]
            )
            sc = orchestration.create_schedule(body, p, db)
            result = {"schedule_id": sc.id, "name": sc.name, "next_run_at": str(sc.next_run_at)}
        elif row.kind == "model_tests":
            from .routers import models as model_routes

            proj, name = row.payload["project"], row.payload["model"]
            before = len(model_routes.get_model(proj, name, p, db)["tests"])
            patch = model_routes.ModelPatch(add_tests=row.payload["tests"])
            after = len(model_routes.update_model(proj, name, patch, p, db)["tests"])
            result = {"model": f"{proj}/{name}", "added": after - before}
        elif row.kind == "sql_model":
            from .routers import models as model_routes

            pl = row.payload
            model = model_routes.ModelIn(name=pl["name"], sql=pl["sql"], description=pl["description"])
            model_routes.create_model(pl["project"], model, p, db)
            result = {"model": f"{pl['project']}/{pl['name']}"}
        elif row.kind == "model_edit":
            from .routers import models as model_routes

            pl = row.payload  # refused when the model changed since the request (ADR-0061)
            patch = model_routes.ModelPatch(sql=pl["sql"], expected_sql=pl["base_sql"])
            model_routes.update_model(pl["project"], pl["name"], patch, p, db)
            result = {"model": f"{pl['project']}/{pl['name']}"}
        elif row.kind == "project_files":
            from . import project_changes

            result = project_changes.apply(row.payload, p, db)
        elif row.kind == "table_columns":
            from .routers import catalog as catalog_routes

            pl = row.payload
            columns = catalog_routes.ColumnsIn(changes=pl["changes"], schema_id=pl["schema_id"], accept_uses=True)
            uses = catalog_routes.check_columns(pl["namespace"], pl["table"], columns, p, PROD, db)["used_by"]
            new = [str(u["name"]) for u in uses if u not in pl["used_by"]]
            if new:  # the person decided without knowing these
                raise HTTPException(409, f"Since the request, {', '.join(new[:5])} started to use these columns")
            catalog_routes.change_columns(pl["namespace"], pl["table"], columns, p, PROD, db)
            result = {"table": f"{pl['namespace']}.{pl['table']}"}
        elif row.kind == "metric":
            from . import metric_defs
            from .routers import metric_definitions as metric_routes

            pl = row.payload
            metric = metric_defs.MetricIn(**pl["metric"])
            if pl["before"] is None:
                metric_routes.create_metric(metric, p, db)
            else:
                now = db.scalar(select(MetricDef).where(MetricDef.name == metric.name))
                if now is None or metric_defs.definition(now) != metric_defs.MetricIn(**pl["before"]):
                    raise HTTPException(409, f"The metric {metric.name} was changed since the request")
                metric_routes.update_metric(metric.name, metric, p, db)
            result = {"metric": metric.name}
        elif row.kind == "dashboard":
            from .routers import dashboards as dashboard_routes

            made = dashboard_routes.create_dashboard(dashboard_routes.DashboardIn(**row.payload), p, db)
            result = {"dashboard_id": made["id"], "name": made["name"]}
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


# --- "always allow" rules (ADR-0056) ------------------------------------------------------------------------------


def _match(row: ActionRequest) -> dict[str, Any]:
    return {"pipeline": row.payload["pipeline"], "params": row.payload.get("params") or {}}


def add_rule(row: ActionRequest, db: Session) -> ActionRule:
    """Always allow requests like ``row`` (an approved pipeline run) from the same app connection."""
    if row.kind not in RULE_KINDS:
        raise ValueError("only pipeline runs can be always allowed")
    if row.status != "approved":
        raise ValueError("approve the request first")
    if not row.grant_id:
        raise ValueError("this request did not come from a connected app")
    match = _match(row)
    rules = list_rules(row.requester_id, db)
    for r in rules:
        if r.grant_id == row.grant_id and r.kind == row.kind and r.match == match:
            return r
    if len(rules) >= MAX_RULES:
        raise ValueError(f"you already have {MAX_RULES} always-allow rules; remove one first")
    rule = ActionRule(user_id=row.requester_id, grant_id=row.grant_id, client=row.client, kind=row.kind, match=match)
    db.add(rule)
    db.commit()
    return rule


def list_rules(user_id: str, db: Session) -> list[ActionRule]:
    """The person's rules whose app connection is still live (a disconnected app's rules no longer apply)."""
    from .oauth import grants_of

    live = {g.id for g in grants_of(user_id, db)}
    rows = db.scalars(select(ActionRule).where(ActionRule.user_id == user_id).order_by(ActionRule.created_at)).all()
    return [r for r in rows if r.grant_id in live]


def delete_rule(rule_id: str, user_id: str, db: Session) -> None:
    rule = db.get(ActionRule, rule_id)
    if rule is None or rule.user_id != user_id:
        raise LookupError("no such rule")
    db.delete(rule)
    db.commit()


def rule_view(rule: ActionRule) -> dict[str, Any]:
    return {
        "id": rule.id,
        "grant_id": rule.grant_id,
        "client": rule.client,
        "kind": rule.kind,
        "match": rule.match,
        "created_at": rule.created_at,
        "uses": rule.uses,
        "last_used_at": rule.last_used_at,
    }


def auto_approve(row: ActionRequest, p: Principal, db: Session) -> bool:
    """Approve ``row`` at once when one of the person's rules for this app connection matches it exactly and the
    rule is under its hourly limit. Runs as ``p`` with the person's current role, like a manual approval."""
    if row.kind not in RULE_KINDS or not row.grant_id or row.status != "pending":
        return False
    match = _match(row)
    rule = next(
        (
            r
            for r in list_rules(row.requester_id, db)
            if r.grant_id == row.grant_id and r.kind == row.kind and r.match == match
        ),
        None,
    )
    if rule is None or not p.has_role("engineer"):
        return False
    at = _now()
    if rule.window_start is None or _aware(rule.window_start) < at - timedelta(hours=1):
        rule.window_start, rule.window_uses = at, 0
    if rule.window_uses >= RULE_PER_HOUR:
        db.commit()
        return False
    rule.window_uses += 1
    rule.uses = (rule.uses or 0) + 1
    rule.last_used_at = at
    db.commit()
    result = approve(row, p, db)
    result["rule_id"] = rule.id
    row.result = dict(result)
    db.commit()
    return True


def reject(row: ActionRequest, db: Session) -> None:
    if row.status != "pending":
        raise ValueError(f"request is {row.status}")
    row.status, row.decided_at = "rejected", _now()
    db.commit()
