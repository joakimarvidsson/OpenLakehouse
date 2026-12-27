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


def test_token_from_env_and_file(monkeypatch, tmp_path):
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["auth"] = req.headers["Authorization"]
        return httpx.Response(200, json={"username": "u", "role": "viewer"})

    monkeypatch.delenv("OLH_USER", raising=False)
    monkeypatch.delenv("OLH_PASSWORD", raising=False)
    monkeypatch.setenv("OLH_TOKEN", "envtok")
    c = Client("http://x")
    assert c._http.headers["Authorization"] == "Bearer envtok"
    monkeypatch.delenv("OLH_TOKEN")
    f = tmp_path / "tok"
    f.write_text("filetok\n")
    monkeypatch.setenv("OLH_TOKEN_FILE", str(f))
    c = Client.from_env(base_url="http://x")
    c._http._transport = httpx.MockTransport(handler)
    assert c.whoami()["username"] == "u" and seen["auth"] == "Bearer filetok"
    monkeypatch.delenv("OLH_TOKEN_FILE")
    with pytest.raises(ValueError):
        Client("http://x")


def test_notebook_methods_quote_segments_and_send_bodies():
    calls = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append((req.method, req.url.raw_path.decode(), req.content.decode()))
        if req.method == "DELETE":
            return httpx.Response(204)
        return httpx.Response(200, json={"ok": True})

    c = _client(handler)
    c.notebooks("My Project")
    c.create_notebook("p", "nb1")
    c.notebook("p", "nb1")
    c.save_notebook("p", "nb1", "x = 1")
    c.run_notebook("p", "nb1", timeout_s=30)
    c.delete_notebook("p", "nb1")
    assert calls[0][:2] == ("GET", "/api/notebooks/My%20Project")
    assert calls[1] == ("POST", "/api/notebooks/p", '{"name":"nb1","template":"gold-features"}')
    assert calls[3][0] == "PUT" and '"source":"x = 1"' in calls[3][2]
    assert calls[4] == ("POST", "/api/notebooks/p/nb1/run", '{"timeout_s":30}')
    assert calls[5][:2] == ("DELETE", "/api/notebooks/p/nb1")
    with pytest.raises(ApiError):
        _client(lambda r: httpx.Response(403, json={"detail": "no"})).notebooks("../x")


def test_read_table_validates_identifiers():
    import io

    import pyarrow as pa
    import pyarrow.parquet as pq

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/sql/export"
        assert b"SELECT * FROM lakehouse.gld_markets.fct_daily_features LIMIT 5" in req.content
        buf = io.BytesIO()
        pq.write_table(pa.table({"a": [1, 2]}), buf)
        return httpx.Response(200, content=buf.getvalue())

    t = _client(handler).read_table("gld_markets", "fct_daily_features", limit=5)
    assert t.num_rows == 2
    with pytest.raises(ValueError):
        _client(handler).read_table("gld_markets; DROP", "x")


def test_sql_sends_engine():
    def handler(req: httpx.Request) -> httpx.Response:
        assert b'"engine":"trino"' in req.content
        return httpx.Response(
            200,
            json={"query_id": "q", "columns": [], "rows": [], "row_count": 0, "truncated": False, "elapsed_ms": 1},
        )

    assert _client(handler).sql("select 1", engine="trino").row_count == 0


def test_notebook_connect_prefers_runner_token_then_request_cookie(monkeypatch):
    from openlakehouse_sdk import notebook as nb

    monkeypatch.delenv("OLH_TOKEN", raising=False)
    monkeypatch.delenv("OLH_TOKEN_FILE", raising=False)
    nb.set_token(None)
    monkeypatch.setattr(nb, "_request_token", lambda: None)
    with pytest.raises(RuntimeError, match="No OpenLakehouse session"):
        nb.connect("http://x")
    monkeypatch.setattr(nb, "_request_token", lambda: "cookietok")
    assert nb.connect("http://x")._http.headers["Authorization"] == "Bearer cookietok"
    nb.set_token("runtok")
    try:
        assert nb.connect("http://x")._http.headers["Authorization"] == "Bearer runtok"
    finally:
        nb.set_token(None)


def test_request_token_reads_marimo_request_cookie(monkeypatch):
    import sys
    import types

    from openlakehouse_sdk import notebook as nb

    req = types.SimpleNamespace(cookies={"olh_nb": "fromcookie"})
    fake = types.SimpleNamespace(app_meta=lambda: types.SimpleNamespace(request=req))
    monkeypatch.setitem(sys.modules, "marimo", fake)
    assert nb._request_token() == "fromcookie"
    req.cookies = {}
    assert nb._request_token() is None


def test_ml_methods_call_the_ml_api():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.method, req.url.path, dict(req.url.params), req.content))
        if req.url.path in ("/api/pipelines/train_tabular/runs", "/api/pipelines/check_model/runs"):
            return httpx.Response(202, json={"id": "r1", "status": "succeeded"})
        return httpx.Response(200, json={"ok": True})

    c = _client(handler)
    c.ml_models()
    c.ml_compare(["a" * 32, "b" * 32])
    c.ml_promote("m 1", 3, reason="best")
    c.train(model_family="lightgbm", hyperparams={"num_leaves": 7})
    c.check_model("m1", version=2)
    c.ask_model("m1", version=2, amount_usd=50_000)
    assert seen[0][:2] == ("GET", "/api/ml/models")
    assert seen[1][2] == {"ids": "a" * 32 + "," + "b" * 32}
    assert seen[2][1] == "/api/ml/models/m%201/promote" or seen[2][1] == "/api/ml/models/m 1/promote"
    import json

    assert json.loads(seen[2][3]) == {"version": 3, "alias": "champion", "reason": "best"}
    assert json.loads(seen[3][3])["params"] == {"model_family": "lightgbm", "hyperparams": '{"num_leaves": 7}'}
    assert json.loads(seen[4][3])["params"] == {"model_name": "m1", "version": 2}
    assert seen[5][1] == "/api/ml/models/m1/ask"
    assert json.loads(seen[5][3]) == {"case": {"amount_usd": 50_000}, "version": 2}
