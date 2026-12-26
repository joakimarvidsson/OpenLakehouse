import pytest
from dlt.sources.helpers.rest_client import paginators as p
from openlakehouse_connectors import params
from openlakehouse_connectors.params import ParamError
from openlakehouse_connectors.pipelines import ingest_file, ingest_rest, ingest_sql

TARGET = {"target_namespace": "brz_demo", "target_table": "orders"}


@pytest.mark.parametrize(
    "ns,tbl",
    [
        ("slv_demo", "x"),
        ("gld_x", "x"),
        ("brz_", "x"),
        ("brz_Demo", "x"),
        ("demo", "x"),
        ("brz_ok", "Bad-Name"),
        (None, "x"),
    ],
)
def test_target_must_be_bronze(ns, tbl):
    with pytest.raises(ParamError):
        params.target(ns, tbl)


def test_target_ok():
    assert params.target("brz_demo", "orders") == "brz_demo.orders"


def test_mode_and_merge_keys():
    assert params.mode("append", None) == ("append", [])
    assert params.mode("MERGE", "id, region") == ("merge", ["id", "region"])
    for m, k in [
        ("merge", None),
        ("append", "id"),
        ("upsert", None),
        ("merge", "id,id"),
        ("merge", "_batch_id"),
        ("merge", "a;b"),
    ]:
        with pytest.raises(ParamError):
            params.mode(m, k)


def test_sql_source():
    assert params.sql_source("public.orders", None) == ("public.orders", None)
    assert params.sql_source(None, "select * from t;") == (None, "select * from t")
    assert params.sql_source(None, "WITH x AS (SELECT 1) SELECT * FROM x")[1].startswith("WITH")
    bad = [
        ("t", "select 1"),
        (None, None),
        ("a.b.c", None),
        ("x; drop table y", None),
        (None, "delete from t"),
        (None, "select 1; drop table t"),
        (None, "update t set a=1"),
    ]
    for t, q in bad:
        with pytest.raises(ParamError):
            params.sql_source(t, q)


@pytest.mark.parametrize(
    "style,opts,cls,attrs",
    [
        ("page_number", '{"total_path": "total_pages"}', p.PageNumberPaginator, {"param_name": "page"}),
        ("page_number", '{"page_param": "p", "base_page": 0}', p.PageNumberPaginator, {"param_name": "p"}),
        ("offset", '{"limit": 40}', p.OffsetPaginator, {"param_name": "offset", "limit": 40, "limit_param": "limit"}),
        ("cursor", '{"cursor_path": "next_cursor"}', p.JSONResponseCursorPaginator, {"cursor_param": "cursor"}),
        ("link_header", None, p.HeaderLinkPaginator, {"links_next_key": "next"}),
        ("json_link", '{"next_url_path": "links.next"}', p.JSONLinkPaginator, {}),
        ("none", None, p.SinglePagePaginator, {}),
    ],
)
def test_paginator_mapping(style, opts, cls, attrs):
    s, o = params.paginator_options(style, opts)
    pag = params.build_paginator(s, o)
    assert isinstance(pag, cls)
    for k, v in attrs.items():
        assert getattr(pag, k) == v


def test_paginator_auto_is_dlt_detection():
    assert params.build_paginator(*params.paginator_options(None, None)) is None


@pytest.mark.parametrize(
    "style,opts",
    [
        ("bogus", None),
        ("offset", None),  # limit required
        ("offset", '{"limit": 0}'),
        ("cursor", "{}"),  # cursor_path required
        ("page_number", '{"base_page": "1"}'),
        ("page_number", '{"unknown": 1}'),
        ("page_number", "[1, 2]"),
        ("page_number", "{not json"),
        ("link_header", '{"links_next_key": 5}'),
    ],
)
def test_paginator_rejects_bad_options(style, opts):
    with pytest.raises(ParamError):
        params.paginator_options(style, opts)


def test_file_source_and_format():
    assert params.file_source("landing/a/b.csv") == ("landing", "landing/a/b.csv")
    assert params.file_source("s3://bkt/x/y.parquet")[0] == "s3"
    assert params.file_source("https://example.org/f.jsonl")[0] == "http"
    for bad in [
        "",
        "warehouse/lakehouse/t.parquet",
        "file:///etc/passwd",
        "s3://bkt",
        "https://u:p@h/x.csv",
        "/etc/passwd",
    ]:
        with pytest.raises(ParamError):
            params.file_source(bad)
    assert params.file_format("auto", "landing/x.NDJSON") == "jsonl"
    assert params.file_format(None, "https://h/x.parquet?sig=1") == "parquet"
    assert params.file_format("csv", "landing/x.txt") == "csv"
    assert params.file_format("auto", "landing/x.PDF") == "document"  # ADR-0100
    with pytest.raises(ParamError):
        params.file_format("auto", "landing/x.png")
    with pytest.raises(ParamError):
        params.file_format("xml", "landing/x.xml")


def test_pipelines_validate_at_submission():
    ok = ingest_sql.resolve_params({"connection": "pg", "table": "orders", **TARGET})
    assert ok["mode"] == "append" and ok["chunk_size"] == 50_000
    cases = [
        (ingest_sql, {"connection": "pg", "table": "orders", "target_namespace": "slv_x", "target_table": "t"}),
        (ingest_sql, {"table": "orders", **TARGET}),
        (ingest_sql, {"connection": "pg", "table": "o", "query": "select 1", **TARGET}),
        (ingest_sql, {"connection": "pg", "table": "o", "mode": "replace", "incremental_column": "id", **TARGET}),
        (ingest_sql, {"connection": "pg", "table": "o", "bogus": 1, **TARGET}),
        (ingest_rest, {"path": "x", **TARGET}),
        (ingest_rest, {"base_url": "http://h", "connection": "c", **TARGET}),
        (ingest_rest, {"base_url": "ftp://h", **TARGET}),
        (ingest_rest, {"base_url": "http://h", "query_params": "[]", **TARGET}),
        (ingest_rest, {"base_url": "http://h", "paginator": "cursor", **TARGET}),
        (ingest_file, {"source": "s3://b/k.csv", **TARGET}),
        (ingest_file, {"source": "landing/x.csv", "connection": "c", **TARGET}),
        (ingest_file, {"source": "landing/x.csv", "csv_delimiter": ";;", **TARGET}),
        (ingest_file, {"source": "landing/../warehouse/lakehouse/t.parquet", **TARGET}),
        (ingest_file, {"source": "landing/a/*/b.csv", **TARGET}),
    ]
    for pl, given in cases:
        with pytest.raises(ValueError):
            pl.resolve_params(given)
