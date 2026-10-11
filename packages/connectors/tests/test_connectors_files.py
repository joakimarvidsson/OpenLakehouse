"""ingest_file from the landing zone (local filesystem stand-in) and over HTTP (synthetic fixture)."""

import json

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from openlakehouse_connectors.pipelines import ConnectorError, ingest_file
from pyarrow import fs

STEP = ingest_file.steps[0].fn


@pytest.fixture
def landing(tmp_path, monkeypatch):
    root = tmp_path / "s3"
    folder = root / "lakehouse" / "landing" / "sales"
    folder.mkdir(parents=True)
    local = fs.SubTreeFileSystem(str(root), fs.LocalFileSystem())
    monkeypatch.setattr("openlakehouse.landing.platform_s3", lambda: local)
    return folder


def _run(make_ctx, catalog, table="sales", **given):
    p = ingest_file.resolve_params({"target_namespace": "brz_files", "target_table": table, **given})
    ctx = make_ctx(p)
    out = STEP(ctx)
    return out, catalog.load_table(f"brz_files.{table}").scan().to_arrow(), ctx


def test_csv_glob_parquet_and_json(make_ctx, catalog, landing):
    (landing / "part-1.csv").write_text("id,amount,ok\n1,2.5,true\n2,3.0,false\n")
    (landing / "part-2.csv").write_text("id,amount,ok\n3,4.5,true\n")
    out, data, ctx = _run(make_ctx, catalog, source="landing/sales/part-*.csv")
    assert out.rows_in == 3 and sorted(data.column("id").to_pylist()) == [1, 2, 3]
    assert data.schema.field("ok").type == pa.bool_()
    assert ctx.edges == [(["s3://lakehouse/landing/sales/part-*.csv"], ["brz_files.sales"])]

    pq.write_table(pa.table({"id": [10, 11], "region": ["eu", "us"]}), landing / "extra.parquet")
    out, data, ctx = _run(make_ctx, catalog, source="landing/sales/extra.parquet")
    assert data.num_rows == 5 and "region" in data.column_names  # additive evolution
    assert any(c["check"].startswith("schema drift") and not c["passed"] for c in ctx.checks)

    (landing / "doc.json").write_text(json.dumps({"items": [{"id": 1, "nested": {"a": 1}}]}))
    out, data, _ = _run(make_ctx, catalog, table="docs", source="landing/sales/doc.json", mode="replace")
    assert data.column("nested__a").to_pylist() == [1]


def test_missing_file_is_a_clean_error(make_ctx, landing):
    target = {"target_namespace": "brz_f", "target_table": "t"}
    p = ingest_file.resolve_params({"source": "landing/sales/none.csv", **target})
    with pytest.raises(ConnectorError, match="file not found"):
        STEP(make_ctx(p))


def test_http_jsonl(make_ctx, catalog, synthetic_api):
    out, data, _ = _run(make_ctx, catalog, table="items", source=f"{synthetic_api}/files/items.jsonl")
    assert out.rows_in == 120 and data.num_rows == 120 and {"dims__w", "dims__h", "tags"} <= set(data.column_names)
