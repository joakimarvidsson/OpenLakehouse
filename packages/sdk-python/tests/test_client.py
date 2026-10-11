import httpx
import pytest
from openlakehouse_sdk import ApiError, Client


def _client(handler) -> Client:
    c = Client.__new__(Client)
    c._http = httpx.Client(base_url="http://x/api", transport=httpx.MockTransport(handler))
    c._http.headers["Authorization"] = "Bearer t"
    return c


def test_sql_maps_result():
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/sql/execute" and req.headers["Authorization"] == "Bearer t"
        return httpx.Response(
            200,
            json={
                "query_id": "q",
                "columns": [{"name": "a", "type": "INTEGER"}],
                "rows": [[1], [2]],
                "row_count": 2,
                "truncated": False,
                "elapsed_ms": 3,
            },
        )

    res = _client(handler).sql("select 1")
    assert res.to_dicts() == [{"a": 1}, {"a": 2}]


def test_errors_raise_with_detail():
    c = _client(lambda req: httpx.Response(403, json={"detail": "Requires role 'engineer'"}))
    with pytest.raises(ApiError) as e:
        c.run_pipeline("x")
    assert e.value.status == 403 and "engineer" in e.value.detail


def test_run_pipeline_waits():
    states = iter(["running", "succeeded"])

    def handler(req: httpx.Request) -> httpx.Response:
        if req.method == "POST":
            return httpx.Response(202, json={"id": "r1", "status": "queued"})
        return httpx.Response(200, json={"id": "r1", "status": next(states)})

    assert _client(handler).run_pipeline("p", wait=True, poll_s=0)["status"] == "succeeded"
