from __future__ import annotations

import re
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from ..db import LineageEdge, OpenLineageEvent, get_db
from ..lakehouse.catalog import layer_of
from ..schemas import LineageEdgeOut, LineageGraph, LineageNode
from ..security import Viewer

router = APIRouter(prefix="/lineage", tags=["lineage"])

# ``<env>:ns.table`` names of tables outside prod (ADR-0034)
_ENV_TABLE = re.compile(r"^[a-z][a-z0-9]{0,15}:(?=[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$)")


def build_graph(edges: list[LineageEdge]) -> LineageGraph:
    """Collapse edge history to the latest edge per (source, target)."""
    latest: dict[tuple[str, str], LineageEdge] = {}
    for e in sorted(edges, key=lambda e: e.at):
        latest[(e.source, e.target)] = e
    nodes: dict[str, LineageNode] = {}
    for src, tgt in latest:
        for n in (src, tgt):
            if n not in nodes:
                is_table = "://" not in n
                nodes[n] = LineageNode(
                    id=n,
                    label=n,
                    kind="table" if is_table else "source",
                    layer=layer_of(_ENV_TABLE.sub("", n).split(".")[0]) if is_table else None,
                )
    return LineageGraph(
        nodes=list(nodes.values()),
        edges=[
            LineageEdgeOut(source=e.source, target=e.target, pipeline=e.pipeline, run_id=e.run_id)
            for e in latest.values()
        ],
    )


@router.get("", response_model=LineageGraph)
def lineage(p: Viewer, db: Annotated[Session, Depends(get_db)]) -> LineageGraph:
    return build_graph(list(db.scalars(select(LineageEdge)).all()))


@router.get("/openlineage")
def openlineage_events(p: Viewer, db: Annotated[Session, Depends(get_db)], limit: int = 200) -> list[dict]:
    """Raw OpenLineage RunEvents, newest first (for export to an OpenLineage backend)."""
    rows = db.scalars(select(OpenLineageEvent).order_by(desc(OpenLineageEvent.id)).limit(min(limit, 1000)))
    return [r.payload for r in rows]
