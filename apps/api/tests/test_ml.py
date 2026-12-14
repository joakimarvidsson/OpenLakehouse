"""ML API (ADR-0022): MLflow UI access rules, UI tokens, promotion RBAC/audit, summaries, RustFS admin signing."""

from __future__ import annotations

import datetime as dt
import types

import httpx
import pytest
from fastapi.testclient import TestClient


# --------------------------------------------------------------------------------------------- access rules
@pytest.mark.parametrize(
    ("method", "uri", "expected"),
    [
        ("GET", "/mlflow/", "read"),
        ("GET", "/mlflow/static-files/static/js/main.js", "read"),
        ("GET", "/mlflow/ajax-api/2.0/mlflow/registered-models/search?max_results=10", "read"),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/runs/search", "read"),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/experiments/search", "read"),
        ("POST", "/mlflow/graphql", "read"),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/registered-models/alias", "write"),
        ("DELETE", "/mlflow/ajax-api/2.0/mlflow/registered-models/alias", "write"),
        ("POST", "/mlflow/api/2.0/mlflow/runs/create", "write"),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/runs/delete", "write"),
        ("PUT", "/mlflow/api/2.0/mlflow-artifacts/artifacts/1/x/model.pkl", "write"),
        ("PATCH", "/mlflow/ajax-api/2.0/mlflow/registered-models/update", "write"),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/runs/search/../delete", "deny"),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/runs/%2e%2e/delete", "deny"),
        ("POST", "/mlflow/ajax-api/3.0/mlflow/gateway/endpoints/create", "deny"),
        ("GET", "/mlflow/ajax-api/3.0/mlflow/gateway/endpoints/list", "deny"),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/gateway-proxy", "deny"),
        ("POST", "/mlflow/ajax-api/3.0/mlflow/secrets/create", "deny"),
        ("POST", "/mlflow/ajax-api/3.0/mlflow/ui-telemetry", "deny"),
        ("GET", "/notebooks/", "deny"),
        ("GET", "/mlflowx/", "deny"),
    ],
)
def test_mlflow_access_rules(method, uri, expected):
    from openlakehouse.ml import mlflow_access

    assert mlflow_access(method, uri) == expected


# --------------------------------------------------------------------------------------------- fake MLflow
class FakeMlflow:
    """Just enough of MLflow's REST API for the control plane's summaries and promotion."""

    def __init__(self) -> None:
        self.aliases: dict[str, str] = {"challenger": "2"}
        self.version_tags: dict[str, dict[str, str]] = {"1": {}, "2": {}}
        self.calls: list[tuple[str, str]] = []

    def _run(self, run_id: str, ic: float) -> dict:
        return {
            "info": {"run_id": run_id, "run_name": f"r-{run_id[:4]}", "experiment_id": "1", "status": "FINISHED"},
            "data": {
                "metrics": [{"key": "test_ic_mean", "value": ic}, {"key": "test_rmse", "value": 0.1}],
                "params": [
                    {"key": "model_family", "value": "lightgbm" if ic > 0.1 else "catboost"},
                    {"key": "seed", "value": "42"},
                ],
                "tags": [{"key": "olh.feature_snapshot_id", "value": "123"}, {"key": "mlflow.user", "value": "x"}],
            },
            "inputs": {
                "dataset_inputs": [
                    {
                        "dataset": {"name": "gld.f", "digest": "d", "source_type": "iceberg", "source": "{}"},
                        "tags": [{"key": "mlflow.data.context", "value": "training"}],
                    }
                ]
            },
        }

    def request(self, method, url, timeout=None, params=None, json=None, **kw):
        path = url.split("/api/2.0/mlflow", 1)[1]
        self.calls.append((method, path))
        runs = {"a" * 32: 0.2, "b" * 32: 0.05}
        if path == "/registered-models/search":
            body = {"registered_models": [{"name": "markets_ret5d"}]}
        elif path == "/registered-models/get":
            if params["name"] != "markets_ret5d":
                return httpx.Response(404, json={"error_code": "RESOURCE_DOES_NOT_EXIST", "message": "nope"})
            body = {
                "registered_model": {
                    "name": "markets_ret5d",
                    "aliases": [{"alias": a, "version": v} for a, v in self.aliases.items()],
                }
            }
        elif path == "/model-versions/search":
            body = {
                "model_versions": [
                    {"version": "1", "run_id": "a" * 32, "status": "READY"},
                    {"version": "2", "run_id": "b" * 32, "status": "READY"},
                ]
            }
        elif path == "/model-versions/get":
            if params["version"] not in ("1", "2"):
                return httpx.Response(404, json={"error_code": "RESOURCE_DOES_NOT_EXIST", "message": "no version"})
            body = {"model_version": {"version": params["version"], "status": "READY"}}
        elif path == "/runs/get":
            body = {"run": self._run(params["run_id"], runs[params["run_id"]])}
        elif path == "/registered-models/alias":
            self.aliases[json["alias"]] = json["version"]
            body = {}
        elif path == "/model-versions/set-tag":
            self.version_tags[json["version"]][json["key"]] = json["value"]
            body = {}
        elif path == "/experiments/search":
            body = {
                "experiments": [
                    {"experiment_id": "1", "name": "markets_ret5d", "lifecycle_stage": "active"},
                    {"experiment_id": "2", "name": "old", "lifecycle_stage": "deleted"},
                ]
            }
        elif path == "/runs/search":
            body = {"runs": [self._run(k, v) for k, v in runs.items()]}
        else:
            return httpx.Response(404, json={"error_code": "ENDPOINT_NOT_FOUND"})
        return httpx.Response(200, json=body)


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse import ml as mlmod
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    monkeypatch.setenv("OLH_MLFLOW_TRACKING_URI", "http://mlflow:5000/mlflow")
    monkeypatch.setenv("OLH_MLFLOW_PUBLIC_PORT", "8083")
    get_settings.cache_clear()
    fake = FakeMlflow()
    monkeypatch.setattr(
        mlmod,
        "httpx",
        types.SimpleNamespace(
            request=fake.request, get=lambda *a, **k: httpx.Response(200, text="3"), HTTPError=httpx.HTTPError
        ),
    )
    tokens, users = {}, {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer", "admin"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            tokens[role] = issue_token(u)[0]
            users[role] = u.id
        db.commit()
    yield {"client": TestClient(create_app(run_startup=False)), "tokens": tokens, "fake": fake, "users": users}


def _h(tok: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"}


def _audit(action: str) -> list:
    from openlakehouse.db import AuditEvent, session_scope
    from sqlalchemy import select

    with session_scope() as db:
        return [
            (e.username, e.outcome, e.detail) for e in db.scalars(select(AuditEvent).where(AuditEvent.action == action))
        ]


def test_models_summary_and_compare(env):
    c, t = env["client"], env["tokens"]
    models = c.get("/api/ml/models", headers=_h(t["viewer"])).json()
    assert [m["name"] for m in models] == ["markets_ret5d"]
    v = {x["version"]: x for x in models[0]["versions"]}
    assert v[2]["aliases"] == ["challenger"] and v[1]["aliases"] == []
    assert v[1]["metrics"]["test_ic_mean"] == 0.2 and v[1]["params"]["model_family"] == "lightgbm"
    exps = c.get("/api/ml/experiments", headers=_h(t["viewer"])).json()
    assert [e["name"] for e in exps] == ["markets_ret5d"]
    runs = c.get("/api/ml/experiments/1/runs", headers=_h(t["viewer"])).json()
    assert {r["run_id"] for r in runs} == {"a" * 32, "b" * 32}
    assert runs[0]["datasets"][0]["source_type"] == "iceberg"
    cmp = c.get(f"/api/ml/runs/compare?ids={'a' * 32},{'b' * 32}", headers=_h(t["viewer"])).json()
    assert cmp["metrics"] == ["test_ic_mean", "test_rmse"] and cmp["differing_params"] == ["model_family"]
    assert c.get("/api/ml/runs/compare?ids=../x", headers=_h(t["viewer"])).status_code == 422
    assert c.get("/api/ml/models/nope", headers=_h(t["viewer"])).status_code == 404
    assert c.get("/api/ml/models", headers={}).status_code == 401


def test_promote_requires_engineer_session_and_is_audited(env):
    c, t, fake = env["client"], env["tokens"], env["fake"]
    for role in ("viewer", "analyst"):
        r = c.post("/api/ml/models/markets_ret5d/promote", json={"version": 1}, headers=_h(t[role]))
        assert r.status_code == 403
    assert "champion" not in fake.aliases
    r = c.post(
        "/api/ml/models/markets_ret5d/promote", json={"version": 1, "reason": "best IC"}, headers=_h(t["engineer"])
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"name": "markets_ret5d", "alias": "champion", "version": 1, "previous_version": None}
    assert fake.aliases["champion"] == "1"
    assert fake.version_tags["1"]["olh.promoted_to_champion_by"] == "engineer"
    r = c.post("/api/ml/models/markets_ret5d/promote", json={"version": 2}, headers=_h(t["admin"]))
    assert r.json()["previous_version"] == "1"
    audits = _audit("ml.promote")
    assert ("engineer", "allowed", "champion: v- -> v1; reason: best IC") in audits
    assert ("admin", "allowed", "champion: v1 -> v2") in audits
    # unknown version / bad alias
    assert (
        c.post("/api/ml/models/markets_ret5d/promote", json={"version": 9}, headers=_h(t["admin"])).status_code == 404
    )
    bad = c.post(
        "/api/ml/models/markets_ret5d/promote", json={"version": 1, "alias": "Bad Alias"}, headers=_h(t["admin"])
    )
    assert bad.status_code == 422


def test_promote_refuses_notebook_tokens(env):
    from openlakehouse.security import Principal, issue_notebook_token

    c = env["client"]
    nb = issue_notebook_token(Principal(env["users"]["engineer"], "engineer", "engineer"), 300, "run")
    r = c.post("/api/ml/models/markets_ret5d/promote", json={"version": 1}, headers=_h(nb))
    assert r.status_code == 403


def test_ui_session_cookie_and_nginx_auth(env):
    c, t = env["client"], env["tokens"]
    # No cookie → 401; bogus cookie → 401.
    assert c.get("/api/ml/mlflow-auth", headers={"X-Original-URI": "/mlflow/"}).status_code == 401
    c.cookies.set("olh_ml", "bogus")
    assert c.get("/api/ml/mlflow-auth", headers={"X-Original-URI": "/mlflow/"}).status_code == 401
    c.cookies.clear()
    tokens = {}
    for role in ("viewer", "engineer"):
        r = c.post("/api/ml/ui-session", headers=_h(t[role]))
        assert r.status_code == 200 and r.json()["path"] == "/mlflow/" and r.json()["port"] == 8083
        cookie = r.headers["set-cookie"]
        assert "olh_ml=" in cookie and "HttpOnly" in cookie and "Path=/mlflow" in cookie
        assert "samesite=strict" in cookie.lower()
        tokens[role] = r.cookies["olh_ml"]
        c.cookies.clear()

    def auth(role, method, uri):
        return c.get(
            "/api/ml/mlflow-auth",
            headers={"X-Original-URI": uri, "X-Original-Method": method, "Cookie": f"olh_ml={tokens[role]}"},
        )

    assert auth("viewer", "GET", "/mlflow/").status_code == 204
    assert auth("viewer", "POST", "/mlflow/ajax-api/2.0/mlflow/runs/search").status_code == 204
    assert auth("viewer", "POST", "/mlflow/ajax-api/2.0/mlflow/registered-models/alias").status_code == 403
    assert auth("viewer", "DELETE", "/mlflow/ajax-api/2.0/mlflow/runs/delete").status_code == 403
    ok = auth("engineer", "POST", "/mlflow/ajax-api/2.0/mlflow/registered-models/alias")
    assert ok.status_code == 204 and ok.headers["X-OLH-User"] == "engineer"
    assert auth("engineer", "POST", "/mlflow/ajax-api/3.0/mlflow/gateway/endpoints/create").status_code == 403
    denied = [d for (_, o, d) in _audit("ml.ui") if o == "denied"]
    assert any("write requires engineer" in d for d in denied)
    # The UI token is not an API token, and session tokens are not UI tokens.
    assert c.get("/api/ml/models", headers=_h(tokens["engineer"])).status_code == 401
    r = c.get("/api/ml/mlflow-auth", headers={"X-Original-URI": "/mlflow/", "Cookie": f"olh_ml={t['admin']}"})
    assert r.status_code == 401
    # Notebook tokens cannot open a UI session.
    from openlakehouse.security import Principal, issue_notebook_token

    nb = issue_notebook_token(Principal(env["users"]["engineer"], "engineer", "engineer"), 300, "run")
    assert c.post("/api/ml/ui-session", headers=_h(nb)).status_code == 403


def test_disabled_user_loses_ui_access(env):
    from openlakehouse.db import User, session_scope

    c, t = env["client"], env["tokens"]
    tok = c.post("/api/ml/ui-session", headers=_h(t["viewer"])).cookies["olh_ml"]
    c.cookies.clear()
    with session_scope() as db:
        db.get(User, env["users"]["viewer"]).disabled = True
        db.commit()
    r = c.get("/api/ml/mlflow-auth", headers={"X-Original-URI": "/mlflow/", "Cookie": f"olh_ml={tok}"})
    assert r.status_code == 401


def test_ml_not_configured(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    monkeypatch.delenv("OLH_MLFLOW_TRACKING_URI", raising=False)
    get_settings.cache_clear()
    with session_scope() as db:
        u = User(username="v", display_name="v", role="viewer", password_hash=hash_password("x" * 12))
        db.add(u)
        db.flush()
        tok = issue_token(u)[0]
        db.commit()
    c = TestClient(create_app(run_startup=False))
    assert c.get("/api/ml/models", headers=_h(tok)).status_code == 503
    st = c.get("/api/ml/status", headers=_h(tok)).json()
    assert st["configured"] is False
    # Training compute (ADR-0040) is reported even without MLflow: PyTorch version and visible GPUs.
    import torch

    assert st["compute"]["torch"] == torch.__version__
    assert st["compute"]["cuda_available"] is torch.cuda.is_available() and isinstance(st["compute"]["devices"], list)


# --------------------------------------------------------------------------------------------- RustFS admin
def test_sigv4_matches_botocore_reference_vector():
    """The expected signature was computed with botocore's SigV4Auth for the same request, credentials and time
    (signed headers host;x-amz-content-sha256;x-amz-date)."""
    from openlakehouse.lakehouse.s3admin import sigv4_headers

    h = sigv4_headers(
        "PUT",
        "http://rustfs:9000/rustfs/admin/v3/add-user?accessKey=olh-mlflow",
        b'{"secretKey": "s", "status": "enabled"}',
        "AKIDEXAMPLE",
        "wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        "us-east-1",
        now=dt.datetime(2026, 10, 17, 12, 0, 0, tzinfo=dt.UTC),
    )
    assert h["x-amz-date"] == "20261017T120000Z" and h["host"] == "rustfs:9000"
    assert h["Authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/20261017/us-east-1/s3/aws4_request, "
        "SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature="
    )
    assert h["Authorization"].endswith(SIGV4_EXPECTED)


SIGV4_EXPECTED = "d265fc9f2b70d2ea78326f5de2746af3795aa66c28c020c1b4c942b565df0f96"


def test_prefix_policy_is_limited_to_the_prefix():
    from openlakehouse.lakehouse.s3admin import prefix_policy

    p = prefix_policy("lakehouse", "/mlflow/")
    obj, lst = p["Statement"]
    assert obj["Resource"] == ["arn:aws:s3:::lakehouse/mlflow/*"]
    assert "s3:ListBucket" in lst["Action"] and lst["Condition"]["StringLike"]["s3:prefix"] == ["mlflow", "mlflow/*"]
    assert all("*" not in a for st in p["Statement"] for a in st["Action"])


# --- online serving (ADR-0036) ---------------------------------------------------------------------------------


class FakeServer:
    def __init__(self):
        self.calls = []

    def predict(self, name, **kw):
        from openlakehouse_ml.serving import ServingError

        self.calls.append((name, kw))
        if name == "missing":
            raise ServingError("Model missing has no version with alias @champion", 404)
        if kw["entities"] is not None:
            rows = kw["reader"]("SELECT 1", {"entities": kw["entities"], "as_of": kw["as_of"]})
            return {"version": 3, "predictions": [{"symbol": r["s"], "prediction": 0.5} for r in rows]}
        return {"version": 3, "predictions": [{"prediction": 0.25} for _ in kw["instances"]]}


@pytest.fixture
def serving(env, monkeypatch):
    import openlakehouse_ml.serving as srv
    from openlakehouse.lakehouse.query import QueryResult
    from openlakehouse.routers import ml as ml_router

    fake = FakeServer()
    monkeypatch.setattr(srv, "model_server", lambda: fake)
    executed = []

    class Q:
        def execute(self, sql, access, limit, params=None, principal=None):
            executed.append((access, params, principal.username))
            return QueryResult("q", [{"name": "s", "type": "VARCHAR"}], [["AAA"]], 1, False, 1, "select")

    monkeypatch.setattr(ml_router, "query_service", lambda: Q())
    return {**env, "server": fake, "executed": executed}


def test_predict_roles_inputs_and_audit(serving):
    c, t = serving["client"], serving["tokens"]
    body = {"instances": [{"ret_1d": 0.1}, {"ret_1d": None}]}
    assert c.post("/api/ml/models/m1/predict", json=body, headers=_h(t["viewer"])).status_code == 403
    r = c.post("/api/ml/models/m1/predict", json=body, headers=_h(t["analyst"]))
    assert r.status_code == 200 and r.json()["predictions"] == [{"prediction": 0.25}] * 2
    name, kw = serving["server"].calls[-1]
    assert name == "m1" and kw["alias"] is None and kw["version"] is None and kw["entities"] is None
    assert any(a[0] == "analyst" and a[1] == "allowed" and "2 prediction" in a[2] for a in _audit("ml.predict"))

    bad = [
        {"instances": []},
        {"version": 1, "alias": "champion", "instances": [{}]},
        {"alias": "Bad Alias", "instances": [{}]},
        {"lookup": {"entities": []}},
    ]
    for b in bad:
        assert c.post("/api/ml/models/m1/predict", json=b, headers=_h(t["analyst"])).status_code == 422, b
    assert c.post("/api/ml/models/bad name!/predict", json=body, headers=_h(t["analyst"])).status_code in (404, 422)
    r = c.post("/api/ml/models/missing/predict", json=body, headers=_h(t["analyst"]))
    assert r.status_code == 404 and "alias" in r.json()["detail"]


def test_predict_lookup_reads_as_the_caller(serving):
    c, t = serving["client"], serving["tokens"]
    body = {"alias": "challenger", "lookup": {"entities": ["AAA"], "as_of": "2024-03-01"}}
    r = c.post("/api/ml/models/m1/predict", json=body, headers=_h(t["engineer"]))
    assert r.status_code == 200 and r.json()["predictions"] == [{"symbol": "AAA", "prediction": 0.5}]
    _, kw = serving["server"].calls[-1]
    assert kw["alias"] == "challenger" and kw["entities"] == ["AAA"] and kw["as_of"] == "2024-03-01"
    # the feature lookup is read-only and runs as the calling user (their own catalog principal, ADR-0035)
    assert serving["executed"] == [("read", {"entities": ["AAA"], "as_of": "2024-03-01"}, "engineer")]


def test_predict_needs_mlflow(serving, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.delenv("OLH_MLFLOW_TRACKING_URI")
    get_settings.cache_clear()
    r = serving["client"].post(
        "/api/ml/models/m1/predict", json={"instances": [{"a": 1}]}, headers=_h(serving["tokens"]["analyst"])
    )
    assert r.status_code == 503
