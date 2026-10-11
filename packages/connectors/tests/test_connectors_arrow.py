import datetime as dt
import decimal

import pyarrow as pa
import pytest
from openlakehouse_connectors.arrow import concat, flatten, records_to_arrow, sanitize
from openlakehouse_connectors.params import ParamError


def test_flatten_nested_and_lists():
    r = flatten({"id": 1, "dims": {"w": 2, "inner": {"x": 3}}, "tags": ["a", "b"], "empty": {}})
    assert r == {"id": 1, "dims__w": 2, "dims__inner__x": 3, "tags": '["a","b"]', "empty": None}


def test_records_to_arrow_handles_sparse_and_mixed_columns():
    t = records_to_arrow([{"a": 1, "b": "x"}, {"a": 2.5, "c": True}, {"a": None, "b": 7}])
    assert t.column_names == ["a", "b", "c"]
    assert t.schema.field("a").type == pa.float64()
    assert t.column("b").to_pylist() == ["x", None, "7"]  # mixed str/int falls back to text
    assert t.column("c").to_pylist() == [None, True, None]


def test_sanitize_types_for_iceberg():
    t = pa.table(
        {
            "u8": pa.array([1], pa.uint8()),
            "u64": pa.array([2], pa.uint64()),
            "i16": pa.array([3], pa.int16()),
            "ns": pa.array([dt.datetime(2024, 1, 1, 12, 0, 0, 123456)], pa.timestamp("ns", tz="Europe/Stockholm")),
            "nul": pa.array([None], pa.null()),
            "dict": pa.array(["x"]).dictionary_encode(),
            "nested": pa.array([{"k": [1, 2], "s": {"x": 1}}]),
            "dec": pa.array([decimal.Decimal("1.25")], pa.decimal128(10, 2)),
        }
    )
    s = sanitize(t)
    types = {f.name: f.type for f in s.schema}
    assert types["u8"] == pa.int32() and types["u64"] == pa.int64() and types["i16"] == pa.int32()
    assert types["ns"] == pa.timestamp("us", tz="UTC")
    assert types["nul"] == pa.string() and types["dict"] == pa.string() and types["nested__k"] == pa.string()
    assert types["dec"] == pa.decimal128(10, 2) and types["nested__s__x"] == pa.int64()
    assert s.column("nested__k").to_pylist() == ["[1, 2]"]
    assert all(f.nullable for f in s.schema)


def test_sanitize_rejects_metadata_column_clash():
    with pytest.raises(ParamError):
        sanitize(pa.table({"_batch_id": ["x"]}))


def test_concat_promotes_chunk_types():
    a = pa.table({"id": pa.array([1], pa.int32()), "v": pa.array([None], pa.null())})
    b = pa.table({"id": pa.array([2], pa.int64()), "v": pa.array(["x"])})
    t = concat([a, b])
    assert t.schema.field("id").type == pa.int64() and t.column("v").to_pylist() == [None, "x"]
