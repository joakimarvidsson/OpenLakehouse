"""``publish_features`` (ADR-0258): the newest values of feature views into the online store.

It reads the table of each view, keeps the newest row of each entity whose values are available now, and writes what
changed into the control-plane database in one transaction. A reader sees the old values or the new ones, never a mix.
Run it on a schedule, or whenever the tables change (ADR-0027). Without names it refreshes all views that are online.
"""

from __future__ import annotations

import json
from typing import Any

from openlakehouse import features as fv
from openlakehouse import online_features as online
from openlakehouse.db import FeatureView, session_scope, utcnow
from openlakehouse.pipelines.base import Param, Pipeline, Step, StepContext, StepOutcome
from pyiceberg.exceptions import NoSuchTableError
from sqlalchemy import select


def _names(raw: str | None) -> list[str]:
    if names := fv.parse_names(raw):
        return names
    with session_scope() as db:
        there = select(FeatureView.name).where(FeatureView.online_at.is_not(None)).order_by(FeatureView.name)
        return list(db.scalars(there))


def validate(p: dict[str, Any]) -> None:
    with session_scope() as db:
        fv.load_views(db, fv.parse_names(p.get("feature_views")))


def publish(ctx: StepContext) -> StepOutcome:
    done: dict[str, dict[str, int]] = {}
    tables = []
    for name in _names(ctx.params.get("feature_views")):
        with session_scope() as db:
            (spec,) = fv.load_views(db, [name])
        try:
            tbl = ctx.catalog.load_table(spec["source_table"])
        except NoSuchTableError:
            raise ValueError(f"table {spec['source_table']} of {name} does not exist") from None
        snap = tbl.current_snapshot()
        if snap is None:
            raise ValueError(f"{spec['source_table']} has no data")
        columns = (spec["entity_column"], spec["time_column"], *spec["features"])
        rows = online.newest(tbl.scan(selected_fields=columns).to_arrow(), spec, utcnow())
        ctx.quality(spec["source_table"], f"{name}: has entities", bool(rows), len(rows), "> 0", warn_only=True)
        with session_scope() as db:
            # Locked, so that two runs at once follow each other.
            view = db.scalar(select(FeatureView).where(FeatureView.name == name).with_for_update())
            if view is None or fv.spec(view) != spec:
                raise ValueError(f"feature view {name} was changed or deleted during the run; run it again")
            changed = online.publish(db, view, rows, snap.snapshot_id)
            db.commit()
        done[name] = {"entities": len(rows), "changed": changed}
        tables.append(spec["source_table"])
        ctx.log(f"{name}: {len(rows):,} entities online, {changed:,} of them new or changed")
    ctx.lineage(list(dict.fromkeys(tables)), [])
    return StepOutcome(
        rows_in=sum(x["entities"] for x in done.values()),
        rows_out=sum(x["changed"] for x in done.values()),
        message=json.dumps(done) if done else "No feature view is online",
    )


publish_features = Pipeline(
    name="publish_features",
    title="ML: put feature views online",
    description="Copies the newest available values of each entity of feature views into the online store, where a "
    "model that has to answer at once finds them in milliseconds. Run it on a schedule or when the tables change.",
    domain="ml",
    params=[Param("feature_views", "string", "", "Comma-separated names. Empty: all views that are online already")],
    validate=validate,
    steps=[Step("publish", "Newest values of each entity", publish, inputs=["<feature view tables>"], outputs=[])],
)
