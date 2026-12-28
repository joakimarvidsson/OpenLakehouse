"""The newest values of feature views, ready for a model that has to answer at once (ADR-0258).

Reading one entity from Iceberg takes a tenth of a second or more. The ``publish_features`` pipeline writes the newest
available row of each entity into the control-plane database, and a lookup is one read by primary key. The rule for
what is available is the one of training sets (ADR-0033): ``event_time + availability_lag_s`` has passed, and
``ttl_s`` has not. The lag is applied when a view is published, the ttl also when it is read.
"""

from __future__ import annotations

import datetime as dt
import math
from decimal import Decimal
from typing import Any

import duckdb
import pyarrow as pa
from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session

from .db import FeatureView, OnlineFeature, utcnow
from .features import SEPARATOR

MAX_ENTITIES = 200_000  # of one view: the control-plane database is no data lake
MAX_ENTITY_CHARS = 256
_AT_ONCE = 1000

Rows = dict[str, tuple[dt.datetime, dict[str, Any]]]  # entity: event time and values


def _plain(x: Any) -> Any:
    if isinstance(x, bool | Decimal):
        x = float(x)  # as in a training set
    return None if isinstance(x, float) and not math.isfinite(x) else x


def _utc(x: dt.datetime) -> dt.datetime:
    return x.astimezone(dt.UTC) if x.tzinfo else x.replace(tzinfo=dt.UTC)


def newest(arrow: pa.Table, spec: dict[str, Any], now: dt.datetime) -> Rows:
    """The newest row of each entity whose values can be used at ``now``."""
    entity, time = (f'"{spec[k]}"' for k in ("entity_column", "time_column"))
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.register("source", arrow)
    until = _utc(now).replace(tzinfo=None) - dt.timedelta(seconds=spec["availability_lag_s"])
    got = con.execute(
        f"SELECT CAST({entity} AS VARCHAR), CAST({time} AS TIMESTAMP) AS at, "  # noqa: S608 — names were checked
        + ", ".join(f'"{f}"' for f in spec["features"])
        + f" FROM source WHERE {entity} IS NOT NULL AND CAST({time} AS TIMESTAMP) <= ? "
        f"QUALIFY row_number() OVER (PARTITION BY {entity} ORDER BY {time} DESC) = 1 LIMIT {MAX_ENTITIES + 1}",
        [until],
    ).fetchall()
    if len(got) > MAX_ENTITIES:
        raise ValueError(f"{spec['name']} has more than {MAX_ENTITIES:,} entities, too many to put online")
    if any(len(r[0]) > MAX_ENTITY_CHARS for r in got):
        raise ValueError(f"{spec['name']} has entities with names longer than {MAX_ENTITY_CHARS} characters")
    return {r[0]: (_utc(r[1]), dict(zip(spec["features"], (_plain(x) for x in r[2:]), strict=True))) for r in got}


def publish(db: Session, view: FeatureView, rows: Rows, snapshot_id: int) -> int:
    """Replace what is online of a view, in one transaction of the caller. Writes only what changed, and returns how
    many entities that were."""
    known = db.execute(
        select(OnlineFeature.entity, OnlineFeature.event_time, OnlineFeature.values).where(
            OnlineFeature.view_id == view.id
        )
    )
    before = {e: (_utc(at), values) for e, at, values in known}
    changed = [e for e, row in rows.items() if before.get(e) != row]
    gone = [e for e in before if e not in rows]
    old = [*gone, *(e for e in changed if e in before)]
    for i in range(0, len(old), _AT_ONCE):
        db.execute(
            delete(OnlineFeature).where(
                OnlineFeature.view_id == view.id, OnlineFeature.entity.in_(old[i : i + _AT_ONCE])
            )
        )
    for i in range(0, len(changed), _AT_ONCE):
        db.execute(
            insert(OnlineFeature),
            [
                {"view_id": view.id, "entity": e, "event_time": rows[e][0], "values": rows[e][1]}
                for e in changed[i : i + _AT_ONCE]
            ],
        )
    view.online_at, view.online_entities, view.online_snapshot_id = utcnow(), len(rows), snapshot_id
    return len(changed) + len(gone)


def take_offline(db: Session, view: FeatureView) -> None:
    db.execute(delete(OnlineFeature).where(OnlineFeature.view_id == view.id))
    view.online_at = view.online_entities = view.online_snapshot_id = None


def read(db: Session, views: list[FeatureView], entities: list[str], now: dt.datetime | None = None) -> list[dict]:
    """For each entity the values of all views, named as in a training set: ``<view>__<feature>``. Values of a view
    that does not know the entity, or whose ttl has passed, are empty, and the view is in ``missing``."""
    now = _utc(now or utcnow())
    found = {
        (view_id, entity): (_utc(at), values)
        for view_id, entity, at, values in db.execute(
            select(OnlineFeature.view_id, OnlineFeature.entity, OnlineFeature.event_time, OnlineFeature.values).where(
                OnlineFeature.view_id.in_([v.id for v in views]), OnlineFeature.entity.in_(entities)
            )
        )
    }
    out = []
    for entity in dict.fromkeys(entities):
        row: dict[str, Any] = {"entity": entity, "values": {}, "event_times": {}, "missing": []}
        for v in views:
            at, values = found.get((v.id, entity), (None, {}))
            if at and v.ttl_s is not None and at + dt.timedelta(seconds=v.availability_lag_s + v.ttl_s) < now:
                at, values = None, {}
            if at is None:
                row["missing"].append(v.name)
            else:
                row["event_times"][v.name] = at
            row["values"].update({f"{v.name}{SEPARATOR}{f}": values.get(f) for f in v.features})
        out.append(row)
    return out
