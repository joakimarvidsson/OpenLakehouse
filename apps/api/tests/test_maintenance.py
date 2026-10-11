"""Table maintenance (ADR-0021): retention selection, orphan detection, parameter validation, and the real
operations on a local pyiceberg catalog (SQLite + file:// warehouse; no services)."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pytest
from openlakehouse import maintenance as mt
from openlakehouse.config import get_settings
from openlakehouse.maintenance import (
    MaintenanceError,
    ObjectInfo,
    RefInfo,
    SnapshotInfo,
    find_orphans,
    match_tables,
    parse_options,
    plan_groups,
    select_expired,
)

H = 3600 * 1000


# ------------------------------------------------------------------ retention selection


def _chain(n: int, start_ms: int = 0, step_ms: int = H) -> list[SnapshotInfo]:
    return [SnapshotInfo(i, i - 1 if i else None, start_ms + i * step_ms) for i in range(n)]


def test_retain_last_keeps_the_newest_ancestors_of_main():
    snaps = _chain(20)
    expired = select_expired(snaps, [RefInfo("main", 19, "branch")], retain_last=5, cutoff_ms=10**15)
    assert expired == set(range(15))


def test_only_snapshots_older_than_the_cutoff_expire():
    snaps = _chain(20)
    expired = select_expired(snaps, [RefInfo("main", 19, "branch")], retain_last=1, cutoff_ms=10 * H)
    assert expired == set(range(10))  # timestamps 0..9h are older than 10h


def test_tags_and_branch_heads_are_never_expired():
    snaps = _chain(20)
    refs = [RefInfo("main", 19, "branch"), RefInfo("audit-2024", 3, "tag"), RefInfo("dev", 8, "branch")]
    expired = select_expired(snaps, refs, retain_last=2, cutoff_ms=10**15)
    assert 3 not in expired and 8 not in expired and 7 not in expired  # dev keeps its own last 2
    assert {18, 19} & expired == set()
    assert expired == set(range(20)) - {3, 7, 8, 18, 19}


def test_retain_last_one_keeps_the_current_snapshot():
    assert select_expired(_chain(3), [RefInfo("main", 2, "branch")], 1, 10**15) == {0, 1}
    assert select_expired([], [], 1, 10**15) == set()


# ------------------------------------------------------------------ orphan detection with a fake listing


def test_orphans_need_to_be_unreferenced_and_older_than_the_window():
    now = 100 * H
    listing = [
        ObjectInfo("s3://b/t/data/live.parquet", 0, 10),
        ObjectInfo("s3a://b/t/data/live2.parquet", 0, 10),  # scheme spelled differently, still referenced
        ObjectInfo("s3://b/t/data/old-orphan.parquet", now - 80 * H, 7),
        ObjectInfo("s3://b/t/data/new-orphan.parquet", now - 10_000, 7),  # in-flight write
        ObjectInfo("s3://b/t/data/unknown-age.parquet", None, 7),
    ]
    live = {"s3://b/t/data/live.parquet", "s3://b/t/data/live2.parquet"}
    scan = find_orphans(listing, live, now, 72 * H)
    assert [o.uri for o in scan.orphans] == ["s3://b/t/data/old-orphan.parquet"]
    assert [o.uri for o in scan.too_recent] == ["s3://b/t/data/new-orphan.parquet"]
    assert [o.uri for o in scan.unknown_age] == ["s3://b/t/data/unknown-age.parquet"]
    assert scan.referenced == 2


# ------------------------------------------------------------------ parameter validation


def _params(**kw):
    return {"tables": "sbx_demo.events", "operations": "expire_snapshots", **kw}


@pytest.mark.parametrize(
    "bad",
    [
        {"tables": ""},
        {"tables": "events"},
        {"tables": "sbx_demo.events; drop"},
        {"tables": "../x.y"},
        {"operations": ""},
        {"operations": "expire_snapshots,vacuum"},
        {"retain_last": 0},
        {"older_than_hours": -1},
        {"orphan_older_than_hours": 0.5},  # below the 1 hour floor
        {"target_file_size_mb": 0},
        {"min_input_files": 1},
        {"compaction_engine": "duckdb"},
    ],
)
def test_invalid_parameters_are_rejected(bad):
    with pytest.raises(MaintenanceError):
        parse_options(_params(**bad), orphan_floor_s=3600)


def test_defaults_are_safe_and_order_is_fixed():
    o = parse_options({"tables": "slv_*.*", "operations": "remove_orphan_files,expire_snapshots"}, orphan_floor_s=3600)
    assert o.dry_run is True and o.retain_last == 5 and o.orphan_older_than_hours == 72
    assert o.operations == ("expire_snapshots", "remove_orphan_files")


def test_orphan_floor_is_one_hour_outside_test_deployments(monkeypatch):
    monkeypatch.setenv("OLH_MAINTENANCE_ORPHAN_MIN_AGE_S", "5")
    get_settings.cache_clear()
    try:
        assert get_settings().orphan_min_age_s == 3600
        monkeypatch.setenv("OLH_ENVIRONMENT", "test")
        get_settings.cache_clear()
        assert get_settings().orphan_min_age_s == 5
    finally:
        get_settings.cache_clear()


def test_pipeline_validates_parameters_at_submit_time():
    with pytest.raises(ValueError):
        mt.pipeline.resolve_params({"tables": "nope"})
    resolved = mt.pipeline.resolve_params({"tables": "sbx_demo.events", "dry_run": "false"})
    assert resolved["dry_run"] is False and resolved["operations"].startswith("rewrite_data_files")


def test_table_patterns():
    idents = ["slv_markets.ohlcv_daily", "slv_markets.ohlcv_rejects", "gld_markets.dim_symbol"]
    assert match_tables("slv_markets.*", idents) == ["slv_markets.ohlcv_daily", "slv_markets.ohlcv_rejects"]
    assert match_tables("*.dim_symbol", idents) == ["gld_markets.dim_symbol"]
    assert match_tables("gld_markets.ohlcv_daily", idents) == []


def test_compaction_planning():
    mb = 1024 * 1024
    files = [(f"a{i}", mb, 0, ("2024-01",)) for i in range(6)]  # 6 x 1 MB → 1 file at 128 MB
    files += [(f"b{i}", 120 * mb, 0, ("2024-02",)) for i in range(6)]  # already well sized
    files += [(f"c{i}", mb, 0, ("2024-03",)) for i in range(3)]  # below min_input_files
    groups, partitions = plan_groups(files, 128 * mb, 5)
    assert partitions == 3 and [g.partition for g in groups] == [("2024-01",)]


# ------------------------------------------------------------------ real operations on a local catalog


class LocalStore:
    """ObjectStore over file:// URIs (what S3Store does for s3://)."""

    def list(self, prefix: str) -> list[ObjectInfo]:
        root = Path(prefix.removeprefix("file://"))
        out = []
        for p in root.rglob("*"):
            if p.is_file():
                out.append(ObjectInfo("file://" + str(p), int(p.stat().st_mtime * 1000), p.stat().st_size))
        return out

    def delete(self, uris: list[str]) -> None:
        for u in uris:
            os.remove(u.removeprefix("file://"))


SCHEMA = pa.schema([("id", pa.int64()), ("symbol", pa.string()), ("px", pa.float64())])


def _checksum(t) -> tuple[int, str]:
    tbl = t.scan().to_arrow().sort_by("id")
    h = hashlib.sha256()
    for row in tbl.to_pylist():
        h.update(repr(row).encode())
    return tbl.num_rows, h.hexdigest()


@pytest.fixture
def table(tmp_path):
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("sbx_maint")
    t = cat.create_table("sbx_maint.events", schema=SCHEMA)
    for i in range(22):  # 22 appends → 22 snapshots, 22 small files
        t.append(pa.table({"id": [2 * i, 2 * i + 1], "symbol": ["AAA", "BBB"], "px": [i * 1.5, i * 2.5]}, SCHEMA))
    return cat.load_table("sbx_maint.events")


def _data_files(t) -> int:
    return len(list(t.scan().plan_files()))


def test_expire_dry_run_then_retain_five(table):
    before = _checksum(table)
    oldest = table.metadata.snapshots[0].snapshot_id
    dry = mt.expire_snapshots(table, LocalStore(), retain_last=5, older_than_hours=0, dry_run=True)
    assert dry["expired_snapshots"] == 17 and dry["files_unreferenced"] > 0 and dry["deleted_files"] == 0
    assert len(table.refresh().metadata.snapshots) == 22
    res = mt.expire_snapshots(table, LocalStore(), retain_last=5, older_than_hours=0, dry_run=False)
    t = table.refresh()
    assert res["expired_snapshots"] == 17 and len(t.metadata.snapshots) == 5
    assert _checksum(t) == before
    assert t.metadata.snapshot_by_id(oldest) is None
    # every retained snapshot is still readable (time travel within the retained window)
    for s in t.metadata.snapshots:
        assert t.scan(snapshot_id=s.snapshot_id).to_arrow().num_rows > 0
    # nothing a live snapshot references was deleted
    for f in mt.live_files(t):
        assert os.path.exists(f.removeprefix("file://")), f


def test_expire_never_removes_tagged_snapshots(table):
    tagged = table.metadata.snapshots[2].snapshot_id
    table.manage_snapshots().create_tag(tagged, "keep-me").commit()
    t = table.refresh()
    mt.expire_snapshots(t, LocalStore(), retain_last=1, older_than_hours=0, dry_run=False)
    t = t.refresh()
    assert t.metadata.snapshot_by_id(tagged) is not None
    assert t.scan(snapshot_id=tagged).to_arrow().num_rows == 6
    assert {s.snapshot_id for s in t.metadata.snapshots} == {tagged, t.current_snapshot().snapshot_id}


def test_compaction_reduces_files_and_keeps_data(table):
    before = _checksum(table)
    old_snapshot = table.current_snapshot().snapshot_id
    dry = mt.rewrite_data_files(table, "sbx_maint.events", 128, 5, "pyiceberg", dry_run=True)
    assert dry["files_to_rewrite"] == 22 and _data_files(table.refresh()) == 22
    res = mt.rewrite_data_files(table, "sbx_maint.events", 128, 5, "pyiceberg", dry_run=False)
    t = table.refresh()
    assert res["engine"] == "pyiceberg" and res["files_before"] == 22 and res["files_after"] == 1
    assert _data_files(t) == 1 and _checksum(t) == before
    assert t.scan(snapshot_id=old_snapshot).to_arrow().num_rows == 44  # older snapshot still readable


def test_compaction_of_a_partitioned_table_rewrites_only_busy_partitions(tmp_path):
    import datetime as dt

    from pyiceberg.catalog.sql import SqlCatalog
    from pyiceberg.partitioning import PartitionField, PartitionSpec
    from pyiceberg.schema import Schema
    from pyiceberg.transforms import MonthTransform
    from pyiceberg.types import DateType, DoubleType, NestedField, StringType

    cat = SqlCatalog("p", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("sbx_p")
    schema = Schema(
        NestedField(1, "symbol", StringType(), required=False),
        NestedField(2, "d", DateType(), required=False),
        NestedField(3, "px", DoubleType(), required=False),
    )
    spec = PartitionSpec(PartitionField(source_id=2, field_id=1000, transform=MonthTransform(), name="d_month"))
    t = cat.create_table("sbx_p.bars", schema=schema, partition_spec=spec)
    arrow = schema.as_arrow()
    for i in range(6):  # six small files in January
        t.append(pa.table({"symbol": ["A"], "d": [dt.date(2024, 1, i + 1)], "px": [float(i)]}, arrow))
    t.append(pa.table({"symbol": ["A"], "d": [dt.date(2024, 2, 1)], "px": [9.0]}, arrow))  # one in February
    t = cat.load_table("sbx_p.bars")
    before = _checksum_cols(t)
    feb = {task.file.file_path for task in t.scan(row_filter="d >= '2024-02-01'").plan_files()}
    assert len(feb) == 1
    res = mt.rewrite_data_files(t, "sbx_p.bars", 128, 5, "pyiceberg", dry_run=False)
    t = t.refresh()
    assert res["partitions"] == 2 and res["partitions_to_rewrite"] == 1 and res["files_after"] == 2
    assert {task.file.file_path for task in t.scan().plan_files()} >= feb  # February's file was not rewritten
    assert _checksum_cols(t) == before


def _checksum_cols(t) -> list:
    tbl = t.scan().to_arrow()
    return sorted(tbl.to_pylist(), key=repr)


def test_orphan_cleanup_removes_only_old_unreferenced_files(table, monkeypatch):
    monkeypatch.setenv("OLH_ENVIRONMENT", "test")
    monkeypatch.setenv("OLH_MAINTENANCE_ORPHAN_MIN_AGE_S", "60")
    get_settings.cache_clear()
    try:
        before = _checksum(table)
        loc = Path(table.metadata.location.removeprefix("file://"))
        old = loc / "data" / "planted-old.parquet"
        new = loc / "data" / "planted-new.parquet"
        for p in (old, new):
            p.write_bytes(b"not referenced by any snapshot")
        two_hours_ago = time.time() - 7200
        os.utime(old, (two_hours_ago, two_hours_ago))
        live = mt.live_files(table)
        dry = mt.remove_orphan_files(table, LocalStore(), 3600, dry_run=True)
        assert dry["orphans"] == ["file://" + str(old)] and old.exists()
        res = mt.remove_orphan_files(table, LocalStore(), 3600, dry_run=False)
        assert res["deleted_files"] == 1 and not old.exists() and new.exists()
        assert res["kept_too_recent"] == 1
        for f in live:
            assert os.path.exists(f.removeprefix("file://")), f
        assert _checksum(table.refresh()) == before
        with pytest.raises(MaintenanceError):
            mt.remove_orphan_files(table, LocalStore(), 30, dry_run=True)  # below the configured floor
    finally:
        get_settings.cache_clear()


def test_orphan_cleanup_refuses_when_the_listing_misses_live_files(table):
    class Elsewhere(LocalStore):
        def list(self, prefix):
            return [ObjectInfo(prefix + "data/x.parquet", 0, 1)]

        def delete(self, uris):  # pragma: no cover — must not be reached
            raise AssertionError("must not delete")

    with pytest.raises(MaintenanceError, match="none of the table's live data files"):
        mt.remove_orphan_files(table, Elsewhere(), 3 * 86400, dry_run=False)


def test_table_stats(table):
    st = mt.table_stats(table)
    assert st["snapshot_count"] == 22 and st["data_files"] == 22 and st["records"] == 44
    assert st["avg_file_size_bytes"] == st["total_size_bytes"] // 22
    assert [r["name"] for r in st["refs"]] == ["main"]
    assert pc.sum(table.scan().to_arrow()["id"]).as_py() == sum(range(44))


def test_table_stats_counts_manifests_when_the_summary_has_no_totals(table):
    """Some writers (e.g. a Spark rewrite) leave the running totals out of the snapshot summary."""
    expected = mt.table_stats(table)

    class NoTotals:
        def __init__(self, tbl):
            self._tbl = tbl

        def __getattr__(self, name):
            return getattr(self._tbl, name)

        def current_snapshot(self):
            return type("Snap", (), {"summary": type("S", (), {"additional_properties": {"operation": "replace"}})()})()

    st = mt.table_stats(NoTotals(table))
    assert st["data_files"] == expected["data_files"] == 22
    assert st["total_size_bytes"] == expected["total_size_bytes"] > 0
    assert st["avg_file_size_bytes"] == expected["avg_file_size_bytes"]
