"""ingest_rest end to end against the synthetic API fixture (in-process) and a local Iceberg catalog."""

import pytest
from openlakehouse.connections import ResolvedConnection
from openlakehouse_connectors import pipelines
from openlakehouse_connectors.pipelines import ConnectorError, ingest_rest

STEP = ingest_rest.steps[0].fn


def _run(make_ctx, catalog, **given):
    params = ingest_rest.resolve_params({"target_namespace": "brz_api", "target_table": "items", **given})
    ctx = make_ctx(params)
    out = STEP(ctx)
    return out, catalog.load_table("brz_api.items").scan().to_arrow(), ctx


@pytest.mark.parametrize(
    "path,records,paginator,options,query",
    [
        ("v1/page/items", "data", "page_number", '{"total_path": "total_pages"}', '{"per_page": 40}'),
        ("v1/page/items", "data", "page_number", None, '{"per_page": 25}'),  # stops on the first empty page
        ("v1/offset/items", "items", "offset", '{"limit": 40, "total_path": "total"}', None),
        ("v1/cursor/items", "results", "cursor", '{"cursor_path": "next_cursor"}', '{"limit": 40}'),
        ("v1/link/items", "$", "link_header", None, None),
    ],
)
def test_paginators_fetch_every_record(make_ctx, catalog, synthetic_api, path, records, paginator, options, query):
    out, data, ctx = _run(
        make_ctx,
        catalog,
        base_url=synthetic_api,
        path=path,
        records=records,
        paginator=paginator,
        paginator_options=options,
        query_params=query,
    )
    assert out.rows_in == out.rows_out == 250
    assert data.num_rows == 250 and sorted(data.column("id").to_pylist()) == list(range(1, 251))
    assert {"dims__w", "dims__h", "tags", "_source", "_batch_id", "_ingested_at"} <= set(data.column_names)
    assert ctx.edges == [([f"{synthetic_api}/{path}"], ["brz_api.items"])]


def test_max_pages_limits_requests(make_ctx, catalog, synthetic_api):
    out, data, _ = _run(
        make_ctx,
        catalog,
        base_url=synthetic_api,
        path="v1/page/items",
        records="data",
        paginator="page_number",
        query_params='{"per_page": 40}',
        max_pages=2,
    )
    assert data.num_rows == 80


def test_bearer_connection_and_merge(make_ctx, catalog, synthetic_api, monkeypatch):
    conn = ResolvedConnection(
        "fixture", "http", {"base_url": synthetic_api, "auth": {"type": "bearer"}}, "olh-fixture-unit-secret"
    )
    monkeypatch.setattr(pipelines, "resolve", lambda name: conn)
    kw = dict(
        connection="fixture",
        path="v1/auth/items",
        records="data",
        paginator="page_number",
        query_params='{"per_page": 100}',
        mode="merge",
        merge_keys="id",
    )
    _run(make_ctx, catalog, **kw)
    out, data, ctx = _run(make_ctx, catalog, **kw)  # second run updates in place
    assert data.num_rows == 250 and "0 inserted, 250 updated" in out.message
    assert all("olh-fixture-unit-secret" not in m for _, m in ctx.logs)


def test_failure_message_is_redacted(make_ctx, catalog, synthetic_api, monkeypatch):
    secret = "Sup3r-Secret-Key/with+chars"  # noqa: S105 — synthetic test value
    conn = ResolvedConnection(
        "fixture",
        "http",
        {"base_url": synthetic_api, "auth": {"type": "api_key", "name": "api_key", "location": "query"}},
        secret,
    )
    monkeypatch.setattr(pipelines, "resolve", lambda name: conn)
    params = ingest_rest.resolve_params(
        {
            "connection": "fixture",
            "path": "v1/auth/items",
            "paginator": "none",
            "target_namespace": "brz_api",
            "target_table": "items",
        }
    )
    with pytest.raises(ConnectorError) as ei:
        STEP(make_ctx(params))
    msg = str(ei.value)
    assert "401" in msg and secret not in msg and "Sup3r" not in msg
    assert ei.value.__cause__ is None and ei.value.__suppress_context__
