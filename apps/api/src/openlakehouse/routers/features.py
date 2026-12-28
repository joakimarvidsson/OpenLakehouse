"""Feature views API (ADR-0033).

Roles: viewer+ list and read views and training sets; analyst+ look up a view's values for one entity as of a time,
with their own read access; engineer+ create, change and delete views. A definition is checked against the source
table's current schema, read with the caller's own catalog access, so nobody can register a view over a table
they cannot read. Every change is audited. Training sets are built by the ``build_training_set`` pipeline.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import time
from typing import Annotated, Any

import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from pyiceberg.exceptions import NoSuchNamespaceError, NoSuchTableError
from pyiceberg.expressions import AlwaysFalse, AlwaysTrue, EqualTo
from pyiceberg.types import IntegerType, LongType, StringType
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import features as fv
from .. import online_features as online
from ..db import FeatureView, get_db, utcnow
from ..lakehouse.catalog import principal_catalog
from ..lakehouse.restricted import visible_tables
from ..security import Analyst, Engineer, Principal, Viewer, audit

router = APIRouter(prefix="/features", tags=["features"])
DB = Annotated[Session, Depends(get_db)]
TRAINING_NAMESPACE = "gld_ml"
TRAINING_PREFIX = "training_"


class ViewIn(BaseModel):
    name: str = Field(min_length=1, max_length=48)
    description: str = Field("", max_length=4000)
    source_table: str = Field(min_length=3, max_length=256)
    entity_column: str = Field(min_length=1, max_length=128)
    time_column: str = Field(min_length=1, max_length=128)
    features: list[str] = Field(min_length=1, max_length=fv.MAX_FEATURES)
    availability_lag_s: int = Field(0, ge=0, le=fv.MAX_LAG_S)
    ttl_s: int | None = Field(None, gt=0)


class ViewPatch(BaseModel):
    description: str | None = Field(None, max_length=4000)
    source_table: str | None = Field(None, min_length=3, max_length=256)
    entity_column: str | None = Field(None, min_length=1, max_length=128)
    time_column: str | None = Field(None, min_length=1, max_length=128)
    features: list[str] | None = Field(None, min_length=1, max_length=fv.MAX_FEATURES)
    availability_lag_s: int | None = Field(None, ge=0, le=fv.MAX_LAG_S)
    ttl_s: int | None = Field(None, gt=0)
    clear_ttl: bool = False


def _out(v: FeatureView) -> dict[str, Any]:
    return {
        **fv.spec(v),
        "id": v.id,
        "description": v.description or "",
        "created_by": v.created_by,
        "created_at": v.created_at,
        "updated_by": v.updated_by,
        "updated_at": v.updated_at,
        "online": {"entities": v.online_entities, "published_at": v.online_at, "snapshot_id": v.online_snapshot_id}
        if v.online_at
        else None,
    }


def _get(db: Session, name: str) -> FeatureView:
    v = db.scalar(select(FeatureView).where(FeatureView.name == name))
    if v is None:
        raise HTTPException(404, f"Feature view {name} not found")
    return v


def _load_table(p: Principal, table: str) -> Any:
    try:
        return principal_catalog(p).load_table(table)
    except (NoSuchTableError, NoSuchNamespaceError):
        raise HTTPException(422, f"Table {table} not found") from None


def _columns(p: Principal, table: str) -> dict[str, str]:
    if not fv.TABLE_RE.fullmatch(table):
        raise HTTPException(422, "source_table must be <namespace>.<table>")
    tbl = _load_table(p, table)
    return {f.name: str(f.type) for f in tbl.schema().as_arrow()}


def _check(p: Principal, d: dict[str, Any]) -> None:
    try:
        fv.check_definition(**d, columns=None)  # cheap checks before touching the catalog
        fv.check_definition(**d, columns=_columns(p, d["source_table"]))
    except ValueError as e:
        raise HTTPException(422, str(e)) from None


@router.get("/views")
def list_views(p: Viewer, db: DB) -> list[dict[str, Any]]:
    return [_out(v) for v in db.scalars(select(FeatureView).order_by(FeatureView.name))]


@router.get("/views/{name}")
def get_view(name: str, p: Viewer, db: DB) -> dict[str, Any]:
    return _out(_get(db, name))


@router.post("/views", status_code=201)
def create_view(body: ViewIn, p: Engineer, db: DB) -> dict[str, Any]:
    d = body.model_dump(exclude={"description"})
    _check(p, d)
    v = FeatureView(**d, description=body.description, created_by=p.username)
    db.add(v)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"Feature view {body.name} already exists") from None
    audit("features.view.create", "allowed", p.username, body.name, json.dumps(fv.spec(v)))
    return _out(v)


@router.patch("/views/{name}")
def update_view(name: str, body: ViewPatch, p: Engineer, db: DB) -> dict[str, Any]:
    v = _get(db, name)
    d = fv.spec(v)
    d.update(body.model_dump(exclude_none=True, exclude={"description", "clear_ttl"}))
    if body.clear_ttl:
        d["ttl_s"] = None
    _check(p, d)
    if d != fv.spec(v):  # what is online belongs to the old definition
        online.take_offline(db, v)
    for k, val in d.items():
        if k != "name":
            setattr(v, k, val)
    if body.description is not None:
        v.description = body.description
    v.updated_by, v.updated_at = p.username, utcnow()
    db.commit()
    audit("features.view.update", "allowed", p.username, name, json.dumps(fv.spec(v)))
    return _out(v)


@router.delete("/views/{name}", status_code=204)
def delete_view(name: str, p: Engineer, db: DB) -> Response:
    v = _get(db, name)
    online.take_offline(db, v)
    db.delete(v)
    db.commit()
    audit("features.view.delete", "allowed", p.username, name)
    return Response(status_code=204)


def _as_utc(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, utc=True)


def _plain(x: Any) -> Any:
    if pd.isna(x):
        return None
    return x.item() if hasattr(x, "item") else x


def only_entity(tbl: Any, column: str, entity: str) -> Any:
    """A filter with which Iceberg's file statistics skip the files without this entity. The comparison in
    ``lookup`` stays the one that counts, so a type that is not handled here only reads more."""
    kind = tbl.schema().find_field(column).field_type
    if isinstance(kind, StringType):
        return EqualTo(column, entity)
    if isinstance(kind, IntegerType | LongType) and re.fullmatch(r"0|-?[1-9][0-9]{0,17}", entity):
        n = int(entity)
        return EqualTo(column, n) if isinstance(kind, LongType) or abs(n) < 2**31 else AlwaysFalse()
    return AlwaysTrue()


def lookup(arrow: Any, spec: dict[str, Any], entity: str, as_of: dt.datetime) -> dict[str, Any]:
    """The newest row of ``entity`` whose values were available at ``as_of`` (same rule as training sets)."""
    df = arrow.to_pandas()
    ent, tcol = spec["entity_column"], spec["time_column"]
    df = df[df[ent].astype(str) == entity]
    if df.empty:
        return {"found": False, "as_of": as_of, "values": None, "event_time": None}
    available = _as_utc(df[tcol]) + pd.Timedelta(seconds=spec["availability_lag_s"])
    cutoff = pd.Timestamp(as_of if as_of.tzinfo else as_of.replace(tzinfo=dt.UTC))
    ok = available <= cutoff
    if spec["ttl_s"] is not None:
        ok &= available >= cutoff - pd.Timedelta(seconds=spec["ttl_s"])
    df = df[ok.to_numpy()]
    if df.empty:
        return {"found": False, "as_of": as_of, "values": None, "event_time": None}
    row = df.sort_values(tcol, kind="mergesort").iloc[-1]
    values = {f: _plain(row[f]) for f in spec["features"]}
    return {"found": True, "as_of": as_of, "event_time": row[tcol], "values": values}


@router.get("/views/{name}/values")
async def view_values(
    name: str,
    p: Analyst,
    db: DB,
    entity: str = Query(min_length=1, max_length=256),
    as_of: dt.datetime | None = None,
) -> dict[str, Any]:
    """Point-in-time lookup for one entity, read with the caller's own catalog access."""
    spec = fv.spec(_get(db, name))
    when = as_of or dt.datetime.now(dt.UTC)

    def _read() -> dict[str, Any]:
        tbl = _load_table(p, spec["source_table"])
        cols = [spec["entity_column"], spec["time_column"], *spec["features"]]
        only = only_entity(tbl, spec["entity_column"], entity)
        arrow = tbl.scan(row_filter=only, selected_fields=tuple(cols)).to_arrow()
        snap = tbl.current_snapshot()
        out = lookup(arrow, spec, entity, when)
        return {"view": name, "entity": entity, "snapshot_id": snap.snapshot_id if snap else None, **out}

    out = await run_in_threadpool(_read)
    audit("features.view.lookup", "allowed", p.username, name, f"entity={entity}")
    return out


class OnlineIn(BaseModel):
    views: list[str] = Field(min_length=1, max_length=20)
    entities: list[Annotated[str, Field(min_length=1, max_length=online.MAX_ENTITY_CHARS)]] = Field(
        min_length=1, max_length=500
    )


def online_rows(p: Principal, db: Session, names: list[str], entities: list[str]) -> list[dict[str, Any]]:
    """The online values of these views. The caller must be able to read the table of each view, which the catalog
    decides anew for every request: the copy opens nothing that the table keeps closed."""
    views = [_get(db, n) for n in dict.fromkeys(names)]
    if off := [v.name for v in views if v.online_at is None]:
        raise HTTPException(409, f"Not online: {', '.join(off)}. An engineer can run the pipeline publish_features")
    for table in dict.fromkeys(v.source_table for v in views):
        _load_table(p, table)
    return online.read(db, views, entities)


@router.post("/online")
def online_values(body: OnlineIn, p: Analyst, db: DB) -> dict[str, Any]:
    """The newest values of up to 500 entities from the online store (ADR-0258), with the names that a training set
    gives them. As fresh as the last run of ``publish_features``: ``published_at`` says when that was."""
    t0 = time.perf_counter()
    rows = online_rows(p, db, body.views, body.entities)
    at = {n: _get(db, n).online_at for n in dict.fromkeys(body.views)}
    audit("features.online.read", "allowed", p.username, ",".join(at), f"{len(rows)} entities")
    return {"rows": rows, "published_at": at, "took_ms": round((time.perf_counter() - t0) * 1000, 1)}


@router.delete("/views/{name}/online", status_code=204)
def take_offline(name: str, p: Engineer, db: DB) -> Response:
    """Remove the copy. The view and its table stay."""
    online.take_offline(db, _get(db, name))
    db.commit()
    audit("features.online.remove", "allowed", p.username, name)
    return Response(status_code=204)


def _total_records(snap: Any) -> int | None:
    if snap is None or snap.summary is None:
        return None
    return int(snap.summary.additional_properties.get("total-records", 0))


@router.get("/training-sets")
def training_sets(p: Viewer) -> list[dict[str, Any]]:
    """Training sets built by ``build_training_set`` that the caller can read (``gld_ml.training_*``)."""
    cat = principal_catalog(p)
    try:
        idents = visible_tables(cat, TRAINING_NAMESPACE)
    except NoSuchNamespaceError:
        return []
    out = []
    for ident in sorted(idents):
        if not ident[-1].startswith(TRAINING_PREFIX):
            continue
        table = f"{TRAINING_NAMESPACE}.{ident[-1]}"
        try:
            tbl = cat.load_table(table)
        except NoSuchTableError:
            continue
        raw = tbl.properties.get("olh.training.definition")
        if not raw:
            continue
        snap = tbl.current_snapshot()
        out.append(
            {
                "name": ident[-1].removeprefix(TRAINING_PREFIX),
                "table": table,
                "definition": json.loads(raw),
                "snapshot_id": snap.snapshot_id if snap else None,
                "built_at": dt.datetime.fromtimestamp(snap.timestamp_ms / 1000, dt.UTC) if snap else None,
                "rows": _total_records(snap),
            }
        )
    return out
