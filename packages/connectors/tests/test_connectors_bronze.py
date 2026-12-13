"""Bronze writes against a local SQLite/filesystem Iceberg catalog (no services)."""

import datetime as dt

import pyarrow as pa
import pytest
from openlakehouse_connectors import bronze
from openlakehouse_connectors.arrow import sanitize
from openlakehouse_connectors.params import ParamError

IDENT = "brz_test.items"
SRC = "postgres://db:5432/app/public.items"


def _rows(table):
    return sorted(table.scan().to_arrow().to_pylist(), key=lambda r: (r["id"], r["_ingested_at"]))


def test_append_adds_metadata_and_lineage(make_ctx, catalog):
    ctx = make_ctx({}, run_id="run-1")
    res = bronze.write(
        ctx, IDENT, sanitize(pa.table({"id": [1, 2], "v": ["a", "b"]})), mode="append", merge_keys=[], source_uri=SRC
    )
    assert res.rows == 2 and res.snapshot_id
    rows = _rows(catalog.load_table(IDENT))
    assert [r["id"] for r in rows] == [1, 2]
    assert {r["_source"] for r in rows} == {SRC} and {r["_batch_id"] for r in rows} == {"run-1"}
    assert all(isinstance(r["_ingested_at"], dt.datetime) for r in rows)
    assert ctx.edges == [([SRC], [IDENT])]
    props = catalog.load_table(IDENT).properties
    assert props["olh.connector"] == "ingest_test" and props["write.parquet.compression-codec"] == "zstd"


def test_additive_schema_evolution_is_recorded_as_warning(make_ctx, catalog):
    bronze.write(
        make_ctx({}), IDENT, sanitize(pa.table({"id": [1], "v": ["a"]})), mode="append", merge_keys=[], source_uri=SRC
    )
    ctx = make_ctx({}, run_id="run-2")
    bronze.write(ctx, IDENT, sanitize(pa.table({"id": [2], "w": [3.5]})), mode="append", merge_keys=[], source_uri=SRC)
    tbl = catalog.load_table(IDENT)
    assert [f.name for f in tbl.schema().fields] == ["id", "v", "_source", "_batch_id", "_ingested_at", "w"]
    drift = next(c for c in ctx.checks if c["check"].startswith("schema drift"))
    assert drift["passed"] is False and drift["warn"] is True and drift["observed"] == "+w, -v"
    rows = _rows(tbl)
    assert rows[0]["w"] is None and rows[1]["v"] is None and rows[1]["w"] == 3.5


def test_merge_updates_once_and_dedupes_batch(make_ctx, catalog):
    first = sanitize(pa.table({"id": [1, 2, 3], "v": ["a", "b", "c"]}))
    bronze.write(make_ctx({}), IDENT, first, mode="merge", merge_keys=["id"], source_uri=SRC)
    ctx = make_ctx({}, run_id="r2")
    second = sanitize(pa.table({"id": [2, 2, 4, None], "v": ["b-old", "b-new", "d", "x"]}))
    res = bronze.write(ctx, IDENT, second, mode="merge", merge_keys=["id"], source_uri=SRC)
    assert "1 inserted, 1 updated" in res.message
    rows = {r["id"]: r["v"] for r in _rows(catalog.load_table(IDENT))}
    assert rows == {1: "a", 2: "b-new", 3: "c", 4: "d"}
    checks = {c["check"]: c for c in ctx.checks}
    assert checks["merge keys unique in batch (id)"]["observed"] == 1
    assert checks["merge keys not null (id)"]["observed"] == 1


def test_merge_requires_key_column(make_ctx):
    with pytest.raises(ParamError):
        bronze.write(
            make_ctx({}), IDENT, sanitize(pa.table({"v": ["a"]})), mode="merge", merge_keys=["id"], source_uri=SRC
        )


def test_replace_overwrites(make_ctx, catalog):
    bronze.write(make_ctx({}), IDENT, sanitize(pa.table({"id": [1, 2]})), mode="append", merge_keys=[], source_uri=SRC)
    bronze.write(make_ctx({}), IDENT, sanitize(pa.table({"id": [9]})), mode="replace", merge_keys=[], source_uri=SRC)
    assert [r["id"] for r in _rows(catalog.load_table(IDENT))] == [9]


def test_empty_batch_on_missing_table_writes_nothing(make_ctx, catalog):
    res = bronze.write(make_ctx({}), IDENT, pa.table({}), mode="append", merge_keys=[], source_uri=SRC)
    assert res.rows == 0 and not catalog.table_exists(IDENT)


@pytest.mark.parametrize(
    "value",
    [41, 2.5, dt.datetime(2024, 5, 1, 10, 30, tzinfo=dt.UTC), dt.date(2024, 5, 1), "abc"],
)
def test_watermark_roundtrip(make_ctx, catalog, value):
    bronze.write(make_ctx({}), IDENT, sanitize(pa.table({"id": [1]})), mode="append", merge_keys=[], source_uri=SRC)
    assert bronze.read_watermark(catalog, IDENT, "updated_at") is None
    bronze.save_watermark(catalog, IDENT, "updated_at", value)
    assert bronze.read_watermark(catalog, IDENT, "updated_at") == value


def test_max_value_requires_column():
    assert bronze.max_value(pa.table({"id": [3, 9, 1]}), "id") == 9
    with pytest.raises(ParamError):
        bronze.max_value(pa.table({"id": [1]}), "ts")
