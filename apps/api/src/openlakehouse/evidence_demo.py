"""Publish a tiny synthetic change stream to temporary Iceberg and query it offline (ADR-0261).

This fixture runs as the local operator. The publication manifest contains the complete synthetic
history. The role boundary applies to the three analytical requests, never to the operator.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import duckdb
import pyarrow as pa
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.schema import Schema
from pyiceberg.types import BooleanType, LongType, NestedField

from .lakehouse import query, tables
from .routers import mcp
from .security import Principal

TABLE = "gld_accounts.balances"
SCHEMA = Schema(
    NestedField(1, "account_id", LongType(), required=True),
    NestedField(2, "version", LongType(), required=True),
    NestedField(3, "balance_cents", LongType(), required=True),
    NestedField(4, "is_deleted", BooleanType(), required=True),
)
MAX_BYTES = 256 * 1024
MAX_EVENTS = 1000
LONG_MAX = (1 << 63) - 1


class Event(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", hide_input_in_errors=True)
    account_id: int = Field(gt=0, le=LONG_MAX)
    version: int = Field(ge=0, le=LONG_MAX)
    balance_cents: int = Field(ge=-LONG_MAX - 1, le=LONG_MAX)
    is_deleted: bool = False


def _object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON field")
    return result


def _events(path: Path | None) -> list[Event]:
    if path is None:
        return [
            Event(account_id=1, version=2, balance_cents=800),
            Event(account_id=1, version=1, balance_cents=400),
            Event(account_id=2, version=1, balance_cents=500),
            Event(account_id=2, version=2, balance_cents=0, is_deleted=True),
            Event(account_id=3, version=1, balance_cents=-200),
            Event(account_id=4, version=1, balance_cents=0),
        ]
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                raise ValueError("expected a regular JSON file")
            data = file.read(MAX_BYTES + 1)
    except OSError:
        raise ValueError("expected a readable regular JSON file") from None
    if len(data) > MAX_BYTES:
        raise ValueError(f"input exceeds {MAX_BYTES} bytes")
    try:
        rows = json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    except (ValueError, RecursionError):
        raise ValueError("expected UTF-8 JSON with unique object keys") from None
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_EVENTS:
        raise ValueError(f"expected a JSON array of 1 to {MAX_EVENTS} events")
    events = []
    for i, row in enumerate(rows, 1):
        try:
            events.append(Event.model_validate(row))
        except ValidationError:
            raise ValueError(f"event {i} does not conform to the account event schema") from None
    return events


def _publish(events: list[Event]) -> tuple[pa.Table, int]:
    # Reordered input and identical redeliveries yield the same logical content. A conflict is ambiguous.
    unique: dict[tuple[int, int], Event] = {}
    for event in events:
        key = event.account_id, event.version
        if unique.setdefault(key, event) != event:
            raise ValueError("conflicting events for the same account and version")
    records = [unique[key].model_dump() for key in sorted(unique)]
    batch = pa.Table.from_pylist(records, schema=SCHEMA.as_arrow())
    with (
        TemporaryDirectory() as warehouse,
        closing(SqlCatalog("demo", uri="sqlite:///:memory:", warehouse=Path(warehouse).as_uri())) as catalog,
    ):
        tables.ensure_namespace(catalog, TABLE.split(".")[0])
        target = tables.ensure_table(catalog, TABLE, SCHEMA)
        target.append(tables.conform(batch, target))
        committed = catalog.load_table(TABLE)
        snapshot = committed.current_snapshot()
        if snapshot is None:
            raise RuntimeError("publication has no snapshot")
        saved = committed.scan(snapshot_id=snapshot.snapshot_id).to_arrow()
        saved = saved.sort_by([("account_id", "ascending"), ("version", "ascending")])
        if saved.to_pylist() != records:
            raise RuntimeError("published rows differ from the validated events")
        return saved, snapshot.snapshot_id


COUNT = "How many active accounts are there?"
TOTAL = "What is the total balance of active accounts in cents?"
# The approved questions select a query, never a string to concatenate into SQL. Rank before filtering tombstones.
LATEST = f"""
WITH latest AS (
    SELECT * FROM {TABLE}
    QUALIFY row_number() OVER (PARTITION BY account_id ORDER BY version DESC) = 1
)
"""
QUESTIONS = {
    COUNT: LATEST + "SELECT count(*) FROM latest WHERE NOT is_deleted",
    TOTAL: LATEST + "SELECT sum(balance_cents) FROM latest WHERE NOT is_deleted",
}


def ask(con: duckdb.DuckDBPyConnection, p: Principal, question: str, digest: str) -> dict[str, Any]:
    """Answer only approved questions on the demo publication, using the production tool's role and SQL guard."""
    result = {"question": question, "role": p.role, "answer": None, "citations": []}
    if not p.has_role(mcp.TOOLS["run_sql"].min_role):
        return result | {"status": "denied", "reason": "role cannot run SQL"}
    sql = QUESTIONS.get(question)
    if not sql:
        return result | {"status": "abstained", "reason": "no approved query for this question"}
    query.check_allowed(sql, "read")
    value = con.execute(sql).fetchone()[0]
    if value is None:
        return result | {"status": "abstained", "reason": "no observations for this measure"}
    return result | {
        "status": "answered",
        "answer": value,
        "sql": sql.strip(),
        "citations": [{"table": TABLE, "sha256": digest}],
    }


def run(path: Path | None = None) -> dict[str, Any]:
    events = _events(path)
    saved, snapshot_id = _publish(events)
    rows = saved.to_pylist()
    digest = hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    analyst = Principal("demo-a", "analyst", "analyst")
    viewer = Principal("demo-v", "viewer", "viewer")
    with query.evaluation_connection() as con:
        con.register("published", saved)
        con.execute(f"CREATE SCHEMA gld_accounts; CREATE TABLE {TABLE} AS SELECT * FROM published")
        examples = [
            ask(con, analyst, COUNT, digest),
            ask(con, viewer, TOTAL, digest),
            ask(con, analyst, "How much interest did these accounts earn last month?", digest),
        ]
    return {
        "schema": "openlakehouse.evidence.v1",
        "mode": "offline",
        "dataset": {
            "name": TABLE,
            "columns": saved.column_names,
            "rows": rows,
            "row_count": len(rows),
            "sha256": digest,
        },
        "publication": {"format": "iceberg", "snapshot_id": snapshot_id, "redeliveries": len(events) - len(rows)},
        "examples": examples,
    }
