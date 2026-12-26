"""Earlier versions of SQL models, dashboards (ADR-0084) and notebooks (ADR-0088).

Every change keeps what it replaced, in the same transaction, so that anyone who may change a model or dashboard can
also go back. What is there now is not stored a second time, and assets from before this feature need no migration.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from .db import AssetVersion, Dashboard, SqlModel, utcnow

KEEP = 50  # versions of one asset; older ones are removed
MODEL_FIELDS = ("name", "namespace", "sql", "description", "tests", "materialization", "unique_key")
DASHBOARD_FIELDS = (
    "name",
    "project",
    "description",
    "layout",
    "parameters",
    "template",
    "cache_ttl_s",
    "refresh_cron",
    "refresh_timezone",
    "created_by",
)
WIDGET_FIELDS = ("id", "title", "saved_query_id", "sql", "engine", "chart", "position", "position_index")


def model_key(project_id: str, name: str) -> str:
    return f"{project_id}/{name}"


def model_content(m: SqlModel) -> dict[str, Any]:
    out = {k: getattr(m, k) for k in MODEL_FIELDS}
    # Values that older rows leave empty, as the API shows them.
    out["tests"], out["unique_key"] = m.tests or [], m.unique_key or []
    out["materialization"] = m.materialization or "table"
    return out


def dashboard_content(d: Dashboard) -> dict[str, Any]:
    widgets = sorted(d.widgets, key=lambda w: w.position_index)
    return {
        **{k: getattr(d, k) for k in DASHBOARD_FIELDS},
        "widgets": [
            # Versions from before ADR-0096 have no metric. Without one it is left out, so that they stay equal.
            {k: getattr(w, k) for k in WIDGET_FIELDS} | ({"metric": w.metric} if w.metric else {})
            for w in widgets
        ],
    }


def _query(kind: str, asset: str) -> Any:
    same = (AssetVersion.kind == kind, AssetVersion.asset == asset)
    return select(AssetVersion).where(*same).order_by(AssetVersion.changed_at.desc(), AssetVersion.id)


def keep(
    db: Session, kind: str, asset: str, content: dict[str, Any], written: tuple[str, datetime], action: str, by: str
) -> None:
    """Add what is about to be replaced to the caller's transaction."""
    now = utcnow()
    db.add(
        AssetVersion(
            kind=kind,
            asset=asset,
            content=content,
            written_by=written[0],
            written_at=written[1],
            action=action,
            changed_by=by,
            changed_at=now,
        )
    )
    db.flush()
    old = db.scalars(_query(kind, asset).offset(KEEP)).all()
    if old:
        db.execute(delete(AssetVersion).where(AssetVersion.id.in_([v.id for v in old])))


def keep_model(db: Session, before: dict[str, Any], m: SqlModel, action: str, by: str) -> None:
    written = (m.updated_by or m.created_by, m.updated_at or m.created_at)
    keep(db, "model", model_key(m.project_id, m.name), before, written, action, by)


def keep_dashboard(db: Session, before: dict[str, Any], d: Dashboard, action: str, by: str) -> None:
    last = db.scalar(_query("dashboard", d.id).limit(1))
    keep(db, "dashboard", d.id, before, (last.changed_by if last else d.created_by, d.updated_at), action, by)


def notebook_key(project_id: str, name: str) -> str:
    return f"{project_id}/{name}"


def keep_notebook(db: Session, project_id: str, name: str, source: str, modified: float, action: str, by: str) -> None:
    """The files of notebooks do not say who wrote them, so that is known only for changes made through the API."""
    asset = notebook_key(project_id, name)
    last = db.scalar(_query("notebook", asset).limit(1))
    if action == "edit" and last is not None and last.action != "delete" and last.content["source"] == source:
        return  # opened again without a change
    written = (last.changed_by if last else "unknown", datetime.fromtimestamp(modified, UTC))
    keep(db, "notebook", asset, {"source": source}, written, action, by)


def move_notebook(db: Session, project_id: str, name: str, to: str) -> None:
    same = (AssetVersion.kind == "notebook", AssetVersion.asset == notebook_key(project_id, name))
    db.execute(update(AssetVersion).where(*same).values(asset=notebook_key(project_id, to)))


def get(db: Session, kind: str, asset: str, version_id: str) -> AssetVersion | None:
    return db.scalar(_query(kind, asset).where(AssetVersion.id == version_id))


def changes(before: dict[str, Any], after: dict[str, Any] | None) -> list[str]:
    """What a change did, in a few words for each part. ``after`` is None when it deleted the asset."""
    if after is None:
        return ["deleted"]
    out = [k.replace("_", " ") for k in after if k != "widgets" and before.get(k) != after[k]]
    old = {w["id"]: w for w in before.get("widgets", [])}
    new = {w["id"]: w for w in after.get("widgets", [])}
    out += [f"widget {w['title']!r} added" for i, w in new.items() if i not in old]
    out += [f"widget {w['title']!r} removed" for i, w in old.items() if i not in new]
    out += [f"widget {w['title']!r} changed" for i, w in new.items() if i in old and old[i] != w]
    return out


def history(db: Session, kind: str, asset: str, now: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Earlier versions, the latest first, each with what the change that replaced it did."""
    out = []
    after = now
    for v in db.scalars(_query(kind, asset)):
        out.append(
            {
                "id": v.id,
                "action": v.action,
                "changed_by": v.changed_by,
                "changed_at": v.changed_at,
                "changes": changes(v.content, None if v.action == "delete" else after),
                "written_by": v.written_by,
                "written_at": v.written_at,
                "content": v.content,
            }
        )
        after = v.content
    return out


def deleted(db: Session, kind: str, existing: set[str], prefix: str = "") -> list[AssetVersion]:
    """The last version of each asset that is gone, the latest first."""
    gone = select(AssetVersion).where(AssetVersion.kind == kind, AssetVersion.action == "delete")
    if prefix:
        gone = gone.where(AssetVersion.asset.startswith(prefix, autoescape=True))
    out: dict[str, AssetVersion] = {}
    for v in db.scalars(gone.order_by(AssetVersion.changed_at.desc()).limit(500)):
        if v.asset not in existing:
            out.setdefault(v.asset, v)
    return list(out.values())[:100]


def forget_project(db: Session, project_id: str) -> None:
    gone = AssetVersion.asset.startswith(model_key(project_id, ""), autoescape=True)
    db.execute(delete(AssetVersion).where(AssetVersion.kind.in_(["model", "notebook"]), gone))
