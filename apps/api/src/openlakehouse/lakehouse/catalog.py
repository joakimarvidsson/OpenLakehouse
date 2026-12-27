"""Iceberg catalog access through Polaris (PyIceberg), scoped by access level."""

from __future__ import annotations

import threading
import time
from datetime import UTC, datetime
from typing import Any, Literal

from pyiceberg.catalog import Catalog, load_catalog
from pyiceberg.table import Table

from ..config import get_settings, scoped_ident  # noqa: F401 — re-exported
from ..security import Principal
from .polaris import READER, WRITER, load_credential

Access = Literal["read", "write"]

LAYER_PREFIXES = {"brz_": "bronze", "slv_": "silver", "gld_": "gold", "plt_": "platform", "sbx_": "sandbox"}


def layer_of(namespace: str) -> str:
    for prefix, layer in LAYER_PREFIXES.items():
        if namespace.startswith(prefix):
            return layer
    return "other"


def access_for(p: Principal) -> Access:
    return "write" if p.has_role("engineer") else "read"


_lock = threading.Lock()
# Keyed by (owner, access, environment, whether with what was shared with them, ADR-0110).
# The owner is "svc" for the shared service principals, else a user id.
_cache: dict[tuple[str, Access, str, bool], tuple[float, Catalog]] = {}
_TTL = 20 * 60

# The columns of tables of "prod" that somebody just opened. Only good for finding tables that fit a question: a
# question about hundreds of tables would otherwise open each of them first. Read a table itself for its columns.
_columns: dict[tuple[str, str], tuple[float, list[tuple[str, str]]]] = {}
_COLUMNS_TTL = 10 * 60


def remember_columns(namespace: str, table: str, tbl: Table) -> list[tuple[str, str]]:
    columns = [(f.name, str(f.field_type)) for f in tbl.schema().fields]
    _columns[(namespace, table)] = (time.monotonic(), columns)
    return columns


def known_columns(namespace: str, table: str) -> list[tuple[str, str]] | None:
    hit = _columns.get((namespace, table))
    return hit[1] if hit else None


def is_recent(namespace: str, table: str) -> bool:
    hit = _columns.get((namespace, table))
    return bool(hit) and time.monotonic() - hit[0] < _COLUMNS_TTL


def _properties(credential: str, scope: str, environment: str) -> dict[str, str]:
    s = get_settings()
    return {
        "type": "rest",
        "uri": f"{s.polaris_url}/api/catalog",
        "warehouse": s.catalog_for(environment),
        "credential": credential,
        "scope": scope,
        "oauth2-server-uri": f"{s.polaris_url}/api/catalog/v1/oauth/tokens",
        "header.Polaris-Realm": s.polaris_realm,
        "header.X-Iceberg-Access-Delegation": "vended-credentials",
    }


def catalog_properties(access: Access, environment: str = "prod") -> dict[str, str]:
    """Catalog client properties of the shared service principal for an access level (pipelines)."""
    cred = load_credential(WRITER if access == "write" else READER)
    return _properties(cred.credential, "PRINCIPAL_ROLE:ALL", environment)


def get_catalog(access: Access, environment: str = "prod") -> Catalog:
    """The platform catalog client for an access level in an environment (ADR-0034; default prod)."""
    key = ("svc", access, environment, False)
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < _TTL:
            return hit[1]
        cat = load_catalog(f"olh-{access}-{environment}", **catalog_properties(access, environment))
        _cache[key] = (time.time(), cat)
        return cat


def user_principals_enabled() -> bool:
    return get_settings().catalog_user_principals


def principal_catalog(p: Principal, environment: str = "prod", access: Access | None = None) -> Catalog:
    """The catalog client of a caller: their own Polaris principal (ADR-0035), scoped to their effective access
    (or ``access`` when given, e.g. "read" for a writer that only browses). Falls back to the shared service
    principal of the same access level when per-user principals are switched off."""
    access = access or access_for(p)
    if not user_principals_enabled():
        return get_catalog(access, environment)
    key = (p.id, access, environment, p.shares)
    with _lock:
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < _TTL:
            return hit[1]
    from . import principals

    oc = principals.credential_for(p, access)
    cat = load_catalog(
        f"olh-u-{p.id}-{access}-{environment}", **_properties(oc.credential.credential, oc.scope, environment)
    )
    with _lock:
        _cache[key] = (time.time(), cat)
    return cat


def forget_owner(owner_id: str) -> None:
    with _lock:
        for key in [k for k in _cache if k[0] == owner_id]:
            del _cache[key]


def reset_catalog_cache() -> None:
    with _lock:
        _cache.clear()
    _columns.clear()


def _register() -> None:
    from . import principals

    principals.on_forget(forget_owner)


_register()


def _ts(ms: int | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, UTC).isoformat()


def table_detail(tbl: Table) -> dict[str, Any]:
    md = tbl.metadata
    ns, name = tbl.name()[-2], tbl.name()[-1]
    snap = tbl.current_snapshot()
    summary = dict(snap.summary.additional_properties) if snap and snap.summary else {}
    schema = tbl.schema()
    spec = tbl.spec()
    return {
        "namespace": ns,
        "name": name,
        "layer": layer_of(ns),
        "location": md.location,
        "format_version": md.format_version,
        "table_uuid": str(md.table_uuid),
        "schema": [
            {"id": f.field_id, "name": f.name, "type": str(f.field_type), "required": f.required, "doc": f.doc}
            for f in schema.fields
        ],
        "partition_spec": [
            {"source": schema.find_column_name(pf.source_id), "transform": str(pf.transform), "name": pf.name}
            for pf in spec.fields
        ],
        "sort_order": [
            {
                "source": schema.find_column_name(sf.source_id),
                "transform": str(sf.transform),
                "direction": str(sf.direction),
            }
            for sf in tbl.sort_order().fields
        ],
        "properties": dict(md.properties),
        "current_snapshot_id": str(snap.snapshot_id) if snap else None,
        "snapshots": [
            {
                "snapshot_id": str(s.snapshot_id),
                "parent_id": str(s.parent_snapshot_id) if s.parent_snapshot_id else None,
                "timestamp": _ts(s.timestamp_ms),
                "operation": s.summary.operation.value if s.summary else None,
                "summary": dict(s.summary.additional_properties) if s.summary else {},
            }
            for s in sorted(md.snapshots, key=lambda s: s.timestamp_ms, reverse=True)
        ],
        "total_records": int(summary.get("total-records", 0)) if snap else 0,
        "total_files": int(summary.get("total-data-files", 0)) if snap else 0,
        "total_size_bytes": int(summary.get("total-files-size", 0)) if snap else 0,
        "last_updated": _ts(md.last_updated_ms),
    }
