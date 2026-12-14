"""Iceberg table maintenance (ADR-0021): snapshot expiry, orphan-file cleanup and small-file compaction.

What runs where (pyiceberg 0.12):

* **Snapshot expiry** – pyiceberg ``table.maintenance.expire_snapshots()`` removes snapshots from the table
  metadata (it does not delete files). The selection (retain the last N snapshots of every branch, only expire
  snapshots older than T, never a branch head or tagged snapshot) is :func:`select_expired`. Files that were
  referenced only by the expired snapshots are then deleted here: ``live files before − live files after``,
  recomputed from the committed metadata, so nothing a remaining snapshot references is touched.
* **Orphan files** – pyiceberg has no ``remove_orphan_files``. :func:`find_orphans` lists the table's location
  with the platform S3 credentials and deletes objects that no snapshot, manifest, metadata-log entry or
  statistics file references *and* that are older than a safety window (default 3 days, never below
  ``Settings.orphan_min_age_s`` = 1 hour), so files of in-flight writes are never removed. Objects with an
  unknown age are kept. The run is refused if the listing contains none of the table's live data files
  (a path-scheme mismatch would otherwise make every file look orphaned).
* **Compaction** – pyiceberg has no ``rewrite_data_files``. Lite profile: partitions with many small files are
  rewritten with a pyiceberg overwrite: read the partition's rows (deletes applied) and atomically replace them
  (``overwrite(rows, overwrite_filter=partition)``), so the table's data is unchanged. Full profile: Spark's
  ``CALL <catalog>.system.rewrite_data_files`` through Spark Connect (``compaction_engine=auto|spark``).
  Neither deletes the replaced files: older snapshots still reference them until they are expired.

All operations support ``dry_run``: they report what would be expired/removed/rewritten without committing or
deleting anything. Interaction with backups: expiring snapshots removes those points from time travel *and* from
any backup taken afterwards; orphan cleanup must not run while ``scripts/backup.sh`` copies objects
(docs/operations.md).
"""

from __future__ import annotations

import fnmatch
import logging
import math
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Protocol

from .config import get_settings
from .pipelines.base import Param, Pipeline, Step, StepContext, StepOutcome

log = logging.getLogger(__name__)

OPERATIONS = ("rewrite_data_files", "expire_snapshots", "remove_orphan_files")
COMPACTION_ENGINES = ("auto", "pyiceberg", "spark")
_TABLE_PATTERN = re.compile(r"[a-z0-9_*?\[\]]{1,63}\.[a-z0-9_*?\[\]]{1,63}")
MAINTENANCE_PROPERTY = "olh.maintenance"


class MaintenanceError(ValueError):
    """Invalid parameters or an unsafe situation; nothing was changed."""


# ------------------------------------------------------------------ parameters


@dataclass(frozen=True)
class Options:
    tables: str
    operations: tuple[str, ...]
    dry_run: bool
    retain_last: int
    older_than_hours: float
    orphan_older_than_hours: float
    target_file_size_mb: int
    min_input_files: int
    compaction_engine: str


def parse_options(params: dict[str, Any], orphan_floor_s: int | None = None) -> Options:
    """Validate pipeline parameters (also called at submit time, so bad values never queue a run)."""
    floor_s = get_settings().orphan_min_age_s if orphan_floor_s is None else orphan_floor_s
    tables = str(params.get("tables") or "").strip().lower()
    if not _TABLE_PATTERN.fullmatch(tables):
        raise MaintenanceError("tables must be '<namespace>.<table>'; '*', '?' and [..] wildcards are allowed")
    ops_raw = params.get("operations") or ""
    ops = [o.strip() for o in (ops_raw.split(",") if isinstance(ops_raw, str) else list(ops_raw)) if o.strip()]
    if not ops:
        raise MaintenanceError(f"operations must name at least one of {list(OPERATIONS)}")
    bad = sorted(set(ops) - set(OPERATIONS))
    if bad:
        raise MaintenanceError(f"unknown operations {bad}; allowed: {list(OPERATIONS)}")
    retain_last = int(params.get("retain_last", 5))
    if not 1 <= retain_last <= 10_000:
        raise MaintenanceError("retain_last must be between 1 and 10000 (the current snapshot is always kept)")
    older = float(params.get("older_than_hours", 120))
    if not (math.isfinite(older) and older >= 0):
        raise MaintenanceError("older_than_hours must be >= 0")
    orphan = float(params.get("orphan_older_than_hours", 72))
    if not math.isfinite(orphan) or orphan * 3600 < floor_s:
        raise MaintenanceError(
            f"orphan_older_than_hours must be at least {floor_s / 3600:g} hours (safety window for in-flight writes)"
        )
    target = int(params.get("target_file_size_mb", 128))
    if not 1 <= target <= 4096:
        raise MaintenanceError("target_file_size_mb must be between 1 and 4096")
    min_files = int(params.get("min_input_files", 5))
    if not 2 <= min_files <= 10_000:
        raise MaintenanceError("min_input_files must be between 2 and 10000")
    engine = str(params.get("compaction_engine") or "auto")
    if engine not in COMPACTION_ENGINES:
        raise MaintenanceError(f"compaction_engine must be one of {list(COMPACTION_ENGINES)}")
    dry = params.get("dry_run", True)
    dry = dry if isinstance(dry, bool) else str(dry).lower() in ("1", "true")
    return Options(
        tables=tables,
        operations=tuple(o for o in OPERATIONS if o in ops),  # fixed order: compact → expire → orphans
        dry_run=dry,
        retain_last=retain_last,
        older_than_hours=older,
        orphan_older_than_hours=orphan,
        target_file_size_mb=target,
        min_input_files=min_files,
        compaction_engine=engine,
    )


def match_tables(pattern: str, idents: Iterable[str]) -> list[str]:
    return sorted(i for i in idents if fnmatch.fnmatchcase(i, pattern))


# ------------------------------------------------------------------ snapshot expiry (pure selection logic)


@dataclass(frozen=True)
class SnapshotInfo:
    snapshot_id: int
    parent_id: int | None
    timestamp_ms: int


@dataclass(frozen=True)
class RefInfo:
    name: str
    snapshot_id: int
    kind: str  # "branch" | "tag"


def select_expired(snapshots: list[SnapshotInfo], refs: list[RefInfo], retain_last: int, cutoff_ms: int) -> set[int]:
    """Snapshots to expire: older than ``cutoff_ms``, not among the ``retain_last`` most recent ancestors of any
    branch head, and not a branch head or tagged snapshot."""
    by_id = {s.snapshot_id: s for s in snapshots}
    keep = {r.snapshot_id for r in refs}
    for r in refs:
        if r.kind != "branch":
            continue
        cur, n = by_id.get(r.snapshot_id), 0
        while cur is not None and n < retain_last:
            keep.add(cur.snapshot_id)
            n += 1
            cur = by_id.get(cur.parent_id) if cur.parent_id is not None else None
    return {s.snapshot_id for s in snapshots if s.snapshot_id not in keep and s.timestamp_ms < cutoff_ms}


def _snapshot_infos(tbl: Any) -> tuple[list[SnapshotInfo], list[RefInfo]]:
    md = tbl.metadata
    snaps = [SnapshotInfo(s.snapshot_id, s.parent_snapshot_id, s.timestamp_ms) for s in md.snapshots]
    refs = [
        RefInfo(name, ref.snapshot_id, "tag" if str(ref.snapshot_ref_type).lower().endswith("tag") else "branch")
        for name, ref in md.refs.items()
    ]
    return snaps, refs


# ------------------------------------------------------------------ referenced files and orphans


def norm(uri: str) -> str:
    """Comparable form of an object URI (s3a:// and s3n:// are s3://)."""
    for scheme in ("s3a://", "s3n://"):
        if uri.startswith(scheme):
            return "s3://" + uri[len(scheme) :]
    return uri


def live_files(tbl: Any, snapshot_ids: set[int] | None = None) -> set[str]:
    """Every file the table metadata references: for each (selected) snapshot its manifest list, manifests and
    all data/delete files they mention (also entries marked deleted — conservative), plus the current metadata
    file, the metadata log and statistics files."""
    md = tbl.metadata
    out: set[str] = set()
    seen_manifests: set[str] = set()
    for s in md.snapshots:
        if snapshot_ids is not None and s.snapshot_id not in snapshot_ids:
            continue
        if s.manifest_list:
            out.add(norm(s.manifest_list))
        for m in s.manifests(tbl.io):
            if m.manifest_path in seen_manifests:
                continue
            seen_manifests.add(m.manifest_path)
            out.add(norm(m.manifest_path))
            for e in m.fetch_manifest_entry(tbl.io, discard_deleted=False):
                out.add(norm(e.data_file.file_path))
    if getattr(tbl, "metadata_location", None):
        out.add(norm(tbl.metadata_location))
    out.update(norm(e.metadata_file) for e in md.metadata_log)
    for st in [*getattr(md, "statistics", []), *getattr(md, "partition_statistics", [])]:
        out.add(norm(st.statistics_path))
    return out


@dataclass(frozen=True)
class ObjectInfo:
    uri: str
    mtime_ms: int | None
    size: int


class ObjectStore(Protocol):
    def list(self, prefix: str) -> list[ObjectInfo]: ...
    def delete(self, uris: list[str]) -> None: ...


class S3Store:
    """Lists and deletes table files with the platform S3 credentials (control plane only)."""

    def __init__(self, filesystem: Any = None) -> None:
        if filesystem is None:
            from .landing import platform_s3

            filesystem = platform_s3()
        self.fs = filesystem

    @staticmethod
    def _key(uri: str) -> str:
        u = norm(uri)
        if not u.startswith("s3://"):
            raise MaintenanceError(f"unsupported table location {uri!r} (only s3:// is supported)")
        return u[len("s3://") :]

    def list(self, prefix: str) -> list[ObjectInfo]:
        from pyarrow import fs

        sel = fs.FileSelector(self._key(prefix).rstrip("/"), recursive=True, allow_not_found=True)
        out = []
        for i in self.fs.get_file_info(sel):
            if i.type != fs.FileType.File:
                continue
            mtime = int(i.mtime.timestamp() * 1000) if i.mtime is not None else None
            out.append(ObjectInfo("s3://" + i.path, mtime, int(i.size or 0)))
        return out

    def delete(self, uris: list[str]) -> None:
        for u in uris:
            self.fs.delete_file(self._key(u))


@dataclass
class OrphanScan:
    orphans: list[ObjectInfo] = field(default_factory=list)
    too_recent: list[ObjectInfo] = field(default_factory=list)
    unknown_age: list[ObjectInfo] = field(default_factory=list)
    referenced: int = 0


def find_orphans(listing: list[ObjectInfo], live: set[str], now_ms: int, min_age_ms: int) -> OrphanScan:
    """Split a listing of the table location into referenced files, orphans older than the window, and
    unreferenced files that are too recent (or of unknown age) to delete."""
    out = OrphanScan()
    for o in listing:
        if norm(o.uri) in live:
            out.referenced += 1
        elif o.mtime_ms is None:
            out.unknown_age.append(o)
        elif now_ms - o.mtime_ms >= min_age_ms:
            out.orphans.append(o)
        else:
            out.too_recent.append(o)
    return out


def table_prefix(tbl: Any) -> str:
    return norm(tbl.metadata.location).rstrip("/") + "/"


def _data_files(tbl: Any) -> set[str]:
    snap = tbl.current_snapshot()
    if snap is None:
        return set()
    return {
        norm(e.data_file.file_path)
        for m in snap.manifests(tbl.io)
        for e in m.fetch_manifest_entry(tbl.io, discard_deleted=True)
    }


def remove_orphan_files(tbl: Any, store: ObjectStore, older_than_s: float, dry_run: bool) -> dict[str, Any]:
    floor = get_settings().orphan_min_age_s
    if older_than_s < floor:
        raise MaintenanceError(f"orphan window {older_than_s:g}s is below the safety floor of {floor}s")
    prefix = table_prefix(tbl)
    listing = [o for o in store.list(prefix) if norm(o.uri).startswith(prefix)]
    live = live_files(tbl)
    current_data = {f for f in _data_files(tbl) if f.startswith(prefix)}
    listed = {norm(o.uri) for o in listing}
    if current_data and not (current_data & listed):
        raise MaintenanceError(
            "the object listing contains none of the table's live data files; refusing to remove anything"
        )
    scan = find_orphans(listing, live, int(time.time() * 1000), int(older_than_s * 1000))
    deleted: list[str] = []
    if not dry_run and scan.orphans:
        # Re-read the committed metadata right before deleting: anything a concurrent commit references stays.
        tbl = tbl.refresh() if hasattr(tbl, "refresh") else tbl
        live_now = live_files(tbl)
        victims = [o.uri for o in scan.orphans if norm(o.uri) not in live_now]
        store.delete(victims)
        deleted = victims
    return {
        "operation": "remove_orphan_files",
        "dry_run": dry_run,
        "location": prefix,
        "listed_files": len(listing),
        "referenced_files": scan.referenced,
        "orphan_files": len(scan.orphans),
        "orphan_bytes": sum(o.size for o in scan.orphans),
        "orphans": [o.uri for o in scan.orphans][:200],
        "deleted_files": len(deleted),
        "kept_too_recent": len(scan.too_recent) + len(scan.unknown_age),
        "older_than_s": older_than_s,
    }


def expire_snapshots(
    tbl: Any, store: ObjectStore, retain_last: int, older_than_hours: float, dry_run: bool
) -> dict[str, Any]:
    snaps, refs = _snapshot_infos(tbl)
    cutoff = int(time.time() * 1000 - older_than_hours * 3600 * 1000)
    expired = select_expired(snaps, refs, retain_last, cutoff)
    keep = {s.snapshot_id for s in snaps} - expired
    before = live_files(tbl)
    after = live_files(tbl, keep) if dry_run else set()
    metadata_files = {norm(e.metadata_file) for e in tbl.metadata.metadata_log}
    if getattr(tbl, "metadata_location", None):
        metadata_files.add(norm(tbl.metadata_location))
    deleted: list[str] = []
    if expired and not dry_run:
        tbl.maintenance.expire_snapshots().by_ids(sorted(expired)).commit()
        tbl = tbl.refresh()
        after = live_files(tbl)
        # Only files the expired snapshots referenced and nothing remaining does; metadata JSON files are kept
        # (the metadata log is pruned by write.metadata.previous-versions-max, orphan cleanup handles the rest).
        victims = sorted(f for f in before - after if f not in metadata_files)
        store.delete(victims)
        deleted = victims
    unreferenced = sorted(f for f in before - after if f not in metadata_files) if dry_run else deleted
    return {
        "operation": "expire_snapshots",
        "dry_run": dry_run,
        "snapshots_before": len(snaps),
        "expired_snapshots": len(expired),
        "expired_ids": [str(i) for i in sorted(expired)][:200],
        "snapshots_after": len(snaps) - len(expired),
        "files_unreferenced": len(unreferenced),
        "deleted_files": len(deleted),
        "retain_last": retain_last,
        "older_than_hours": older_than_hours,
        "protected_refs": [r.name for r in refs],
    }


# ------------------------------------------------------------------ compaction


@dataclass
class FileGroup:
    key: str
    spec_id: int
    partition: tuple[Any, ...]
    files: list[tuple[str, int]] = field(default_factory=list)  # (path, size)

    @property
    def size(self) -> int:
        return sum(s for _, s in self.files)


def plan_groups(files: Iterable[tuple[str, int, int, tuple[Any, ...]]], target_bytes: int, min_input_files: int):
    """``files``: (path, size, spec_id, partition values). A partition is rewritten when it has at least
    ``min_input_files`` files and more files than its size needs at the target file size."""
    groups: dict[tuple[int, tuple[Any, ...]], FileGroup] = {}
    for path, size, spec_id, part in files:
        g = groups.setdefault((spec_id, part), FileGroup(key=f"{spec_id}:{part!r}", spec_id=spec_id, partition=part))
        g.files.append((path, size))
    chosen = []
    for g in groups.values():
        ideal = max(1, math.ceil(g.size / target_bytes))
        if len(g.files) >= min_input_files and len(g.files) > ideal:
            chosen.append(g)
    return sorted(chosen, key=lambda g: g.key), len(groups)


def _month_start(months: int) -> date:
    return date(1970 + months // 12, months % 12 + 1, 1)


def partition_filter(tbl: Any, group: FileGroup) -> Any | None:
    """A row filter selecting exactly the rows of ``group``'s partition, or None when a transform is not
    supported (the caller then rewrites the whole table). Identity, year, month and day are supported."""
    from pyiceberg.expressions import AlwaysTrue, And, EqualTo, GreaterThanOrEqual, IsNull, LessThan
    from pyiceberg.transforms import DayTransform, IdentityTransform, MonthTransform, YearTransform

    spec = tbl.specs()[group.spec_id]
    if not spec.fields:
        return AlwaysTrue()
    schema = tbl.schema()
    expr: Any = AlwaysTrue()
    for pf, value in zip(spec.fields, group.partition, strict=False):
        col = schema.find_column_name(pf.source_id)
        if col is None:
            return None
        t = pf.transform
        if value is None:
            part: Any = IsNull(col)
        elif isinstance(t, IdentityTransform):
            part = EqualTo(col, value)
        elif isinstance(t, (YearTransform, MonthTransform, DayTransform)):
            if isinstance(t, YearTransform):
                lo, hi = date(1970 + value, 1, 1), date(1971 + value, 1, 1)
            elif isinstance(t, MonthTransform):
                lo, hi = _month_start(value), _month_start(value + 1)
            else:
                lo = date.fromordinal(date(1970, 1, 1).toordinal() + value)
                hi = date.fromordinal(lo.toordinal() + 1)
            if str(schema.find_field(pf.source_id).field_type) != "date":
                return None
            part = And(GreaterThanOrEqual(col, lo.isoformat()), LessThan(col, hi.isoformat()))
        else:
            return None
        expr = part if isinstance(expr, AlwaysTrue) else And(expr, part)
    return expr


def _current_files(tbl: Any) -> list[tuple[str, int, int, tuple[Any, ...]]]:
    out = []
    for task in tbl.scan().plan_files():
        f = task.file
        part = tuple(f.partition) if f.partition is not None else ()
        out.append((f.file_path, int(f.file_size_in_bytes), int(f.spec_id or 0), part))
    return out


def _spark_available() -> bool:
    s = get_settings()
    return bool(s.spark_connect_url and s.spark_connect_token)


def rewrite_data_files(
    tbl: Any, ident: str, target_mb: int, min_input_files: int, engine: str, dry_run: bool
) -> dict[str, Any]:
    target = target_mb * 1024 * 1024
    files = _current_files(tbl)
    groups, partitions = plan_groups(files, target, min_input_files)
    use = "spark" if engine == "spark" or (engine == "auto" and _spark_available()) else "pyiceberg"
    if use == "spark" and not _spark_available():
        raise MaintenanceError("compaction_engine=spark needs the full profile (Spark Connect)")
    result: dict[str, Any] = {
        "operation": "rewrite_data_files",
        "dry_run": dry_run,
        "engine": use,
        "files_before": len(files),
        "partitions": partitions,
        "partitions_to_rewrite": len(groups),
        "files_to_rewrite": sum(len(g.files) for g in groups),
        "bytes_to_rewrite": sum(g.size for g in groups),
        "target_file_size_mb": target_mb,
        "min_input_files": min_input_files,
    }
    if dry_run or not groups:
        result["files_after"] = len(files)
        return result
    if use == "spark":
        from .lakehouse.spark_engine import rewrite_data_files as spark_rewrite

        result["spark"] = spark_rewrite(ident, target, min_input_files)
    else:
        result.update(_rewrite_pyiceberg(tbl, groups, files))
    result["files_after"] = len(_current_files(tbl.refresh()))
    return result


def _rewrite_pyiceberg(tbl: Any, groups: list[FileGroup], files: list[tuple[str, int, int, tuple[Any, ...]]]):
    from pyiceberg.expressions import AlwaysTrue

    max_rows = get_settings().maintenance_compaction_max_rows
    filters = [partition_filter(tbl, g) for g in groups]
    if any(f is None for f in filters):
        filters = [AlwaysTrue()]  # unsupported transform: rewrite the whole table in one commit
    rewritten_rows = 0
    commits = 0
    for flt in filters:
        rows = tbl.scan(row_filter=flt).to_arrow()
        if rows.num_rows == 0:
            continue
        if rows.num_rows > max_rows:
            raise MaintenanceError(
                f"partition has {rows.num_rows} rows (> {max_rows}); compact it with Spark (full profile)"
            )
        # Atomic: delete exactly these rows and append them again in one commit; a concurrent commit makes it
        # fail (CommitFailedException) without changing the table.
        tbl.overwrite(rows, overwrite_filter=flt, snapshot_properties={MAINTENANCE_PROPERTY: "rewrite_data_files"})
        tbl = tbl.refresh()
        rewritten_rows += rows.num_rows
        commits += 1
    return {"rewritten_rows": rewritten_rows, "commits": commits}


# ------------------------------------------------------------------ table statistics (Data Explorer panel)


def table_stats(tbl: Any) -> dict[str, Any]:
    md = tbl.metadata
    snap = tbl.current_snapshot()
    summary = dict(snap.summary.additional_properties) if snap and snap.summary else {}
    files = int(summary.get("total-data-files", 0) or 0)
    size = int(summary.get("total-files-size", 0) or 0)
    if snap is not None and ("total-data-files" not in summary or "total-files-size" not in summary):
        # Not every writer records the running totals in the snapshot summary: count from the manifests.
        current = _current_files(tbl)
        files, size = len(current), sum(f[1] for f in current)
    refs = [
        {"name": n, "snapshot_id": str(r.snapshot_id), "type": str(r.snapshot_ref_type).lower().split(".")[-1]}
        for n, r in md.refs.items()
    ]
    oldest = min((s.timestamp_ms for s in md.snapshots), default=None)
    return {
        "snapshot_count": len(md.snapshots),
        "oldest_snapshot_ms": oldest,
        "data_files": files,
        "delete_files": int(summary.get("total-delete-files", 0) or 0),
        "total_size_bytes": size,
        "avg_file_size_bytes": int(size / files) if files else 0,
        "records": int(summary.get("total-records", 0) or 0),
        "refs": refs,
        "metadata_log_entries": len(md.metadata_log),
    }


# ------------------------------------------------------------------ pipeline plugin


def _record(ctx: StepContext, ident: str, op: str, dry_run: bool, status: str, detail: dict[str, Any]) -> None:
    from .db import MaintenanceRecord, session_scope
    from .lakehouse.catalog import scoped_ident

    with session_scope() as db:
        db.add(
            MaintenanceRecord(
                table_ident=scoped_ident(getattr(ctx, "environment", "prod"), ident),
                run_id=ctx.run_id,
                operation=op,
                dry_run=dry_run,
                status=status,
                detail=detail,
            )
        )
        db.commit()


def _all_tables(catalog: Any) -> list[str]:
    out = []
    for ns in catalog.list_namespaces():
        for t in catalog.list_tables(ns):
            out.append(".".join(t))
    return out


def _run(ctx: StepContext) -> StepOutcome:
    opts = parse_options(ctx.params)
    idents = match_tables(opts.tables, _all_tables(ctx.catalog))
    if not idents:
        raise MaintenanceError(f"no table matches {opts.tables!r}")
    store = S3Store()
    ctx.log(
        f"{'DRY RUN: ' if opts.dry_run else ''}{', '.join(opts.operations)} on {len(idents)} table(s): {idents[:20]}"
    )
    failures = 0
    for ident in idents:
        for op in opts.operations:
            tbl = ctx.catalog.load_table(ident)
            try:
                if op == "rewrite_data_files":
                    res = rewrite_data_files(
                        tbl, ident, opts.target_file_size_mb, opts.min_input_files, opts.compaction_engine, opts.dry_run
                    )
                    msg = (
                        f"{res['files_to_rewrite']} file(s) in {res['partitions_to_rewrite']} partition(s) "
                        f"{'would be' if opts.dry_run else 'were'} rewritten with {res['engine']}; "
                        f"data files {res['files_before']} -> {res['files_after']}"
                    )
                elif op == "expire_snapshots":
                    res = expire_snapshots(tbl, store, opts.retain_last, opts.older_than_hours, opts.dry_run)
                    msg = (
                        f"{res['expired_snapshots']} of {res['snapshots_before']} snapshot(s) "
                        f"{'would be' if opts.dry_run else 'were'} expired; "
                        f"{res['files_unreferenced']} file(s) {'would be' if opts.dry_run else 'were'} deleted"
                    )
                else:
                    res = remove_orphan_files(tbl, store, opts.orphan_older_than_hours * 3600, opts.dry_run)
                    msg = (
                        f"{res['orphan_files']} orphan file(s) ({res['orphan_bytes']} bytes) "
                        f"{'would be' if opts.dry_run else 'were'} removed; {res['kept_too_recent']} "
                        f"unreferenced file(s) younger than the window kept"
                    )
                _record(ctx, ident, op, opts.dry_run, "succeeded", res)
                ctx.log(f"{ident}: {op}: {msg}")
            except Exception as e:  # noqa: BLE001 — record per table/operation, continue with the rest
                failures += 1
                _record(ctx, ident, op, opts.dry_run, "failed", {"error": str(e)[:2000]})
                ctx.log(f"{ident}: {op} failed: {e}", "ERROR")
    if failures:
        raise RuntimeError(f"{failures} maintenance operation(s) failed; see the run log")
    return StepOutcome(rows_in=len(idents), message=f"{len(idents)} table(s), {len(opts.operations)} operation(s)")


def _validate(params: dict[str, Any]) -> None:
    parse_options(params)


pipeline = Pipeline(
    name="table_maintenance",
    title="Iceberg table maintenance",
    description="Compaction of small files, snapshot expiry and orphan-file cleanup for Iceberg tables "
    "(ADR-0021). Dry run by default; engineers only. Expiring snapshots limits time travel and what later "
    "backups contain.",
    domain="platform",
    steps=[
        Step(
            name="maintain",
            description="rewrite_data_files → expire_snapshots → remove_orphan_files on every matching table",
            fn=_run,
        )
    ],
    params=[
        Param("tables", "string", "", "Table or pattern '<namespace>.<table>' (wildcards * ? [..])"),
        Param(
            "operations",
            "string",
            "rewrite_data_files,expire_snapshots,remove_orphan_files",
            "Comma-separated: rewrite_data_files, expire_snapshots, remove_orphan_files",
        ),
        Param("dry_run", "boolean", True, "Only report what would change (default)"),
        Param("retain_last", "integer", 5, "Snapshots to keep per branch (>= 1)"),
        Param("older_than_hours", "number", 120, "Only expire snapshots older than this"),
        Param("orphan_older_than_hours", "number", 72, "Only delete unreferenced files older than this (>= 1 h)"),
        Param("target_file_size_mb", "integer", 128, "Target data file size for compaction"),
        Param("min_input_files", "integer", 5, "Rewrite a partition only when it has at least this many files"),
        Param("compaction_engine", "string", "auto", "auto (Spark in the full profile), pyiceberg or spark"),
    ],
    validate=_validate,
)
