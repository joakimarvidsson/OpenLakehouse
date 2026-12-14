"""ML lifecycle (ADR-0022) against the running stack: two model families trained on the Gold features with
``train_tabular`` (tracked in MLflow, registered as ``@challenger``), compared through the API, promoted to
``@champion`` (engineer+, audited), scored by ``batch_inference`` into ``gld_ml.predictions_<model>``;
reproducibility (same snapshot + params -> same metrics and prediction hash); the MLflow UI behind the platform
(nginx auth_request on the ML origin: viewer reads, engineer writes, nobody unauthenticated); artifacts under the
RustFS ``mlflow/`` prefix with a prefix-scoped identity, not readable anonymously; the train-and-compare
notebook template run as a viewer. Needs the Gold tables from ``test_01_slice`` (built here when run alone).
"""

from __future__ import annotations

import json
import os

import httpx
import pytest
from pyarrow import fs

from .conftest import API, S3

ML_ORIGIN = os.environ.get("OLH_E2E_ML_ORIGIN", "https://web:8083")
FEATURES = "gld_markets.fct_daily_features"
PARAMS = {"symbols": 12, "seed": 7, "start_date": "2024-01-01", "end_date": "2024-03-31"}
DENIED = "ACCESS_DENIED|AccessDenied|403"


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


def run_ok(api, pipeline: str, params: dict) -> dict:
    run = api.wait_run(api.ok("POST", f"/pipelines/{pipeline}/runs", json={"params": params})["id"], timeout=900)
    assert run["status"] == "succeeded", (pipeline, run.get("error"))
    return run


def message(run: dict) -> dict:
    """The JSON summary the ML pipelines put in their (single) step's message."""
    return json.loads(run["steps"][-1]["message"])


@pytest.fixture(scope="module")
def model(suffix) -> str:
    return f"e2e_ml_{suffix}"


@pytest.fixture(scope="module", autouse=True)
def gold(users):
    if users["analyst"].get(f"/catalog/tables/{FEATURES.replace('.', '/')}").status_code != 200:
        run_ok(users["engineer"], "markets_medallion", PARAMS)


@pytest.fixture(scope="module")
def trained(users, model) -> dict[str, dict]:
    """Two families on the same snapshot of the Gold features, trained by an engineer."""
    eng = users["engineer"]
    out = {}
    for family, hp in (("lightgbm", {"num_boost_round": 60, "num_leaves": 15}), ("sklearn-linear", {})):
        run = run_ok(
            eng,
            "train_tabular",
            {"model_name": model, "model_family": family, "hyperparams": json.dumps(hp), "embargo": 5, "seed": 42},
        )
        out[family] = {"run": run, **message(run)}
    return out


def ui_cookie(api) -> str:
    r = api.post("/ml/ui-session")
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"]
    assert "HttpOnly" in cookie and "Path=/mlflow" in cookie and "SameSite=strict" in cookie.replace("Strict", "strict")
    return r.cookies["olh_ml"]


def ml(method: str, path: str, cookie: str | None = None, **kw) -> httpx.Response:
    cookies = {"olh_ml": cookie} if cookie else None
    return httpx.request(method, f"{ML_ORIGIN}{path}", cookies=cookies, timeout=60, **kw)


# --- service ----------------------------------------------------------------------------------------------------
def test_mlflow_is_up_and_reported(admin):
    services = {s["name"]: s for s in admin.ok("GET", "/health")["services"]}
    assert services["mlflow"]["status"] == "up", services.get("mlflow")
    st = admin.ok("GET", "/ml/status")
    assert st["configured"] and st["reachable"] and st["version"].startswith("3.")
    caps = {c["feature"]: c for c in admin.ok("GET", "/capabilities")}
    row = caps["Experiment tracking and model registry (MLflow)"]
    assert row["status"] == "implemented" and row["active"]


def test_mlflow_server_is_not_on_the_platform_network():
    # only the internal 'ml' network reaches the tracking server; this runner sits on the platform network
    with pytest.raises(httpx.HTTPError):
        httpx.get("http://mlflow:5000/mlflow/health", timeout=5)


# --- train, compare, register -----------------------------------------------------------------------------------
def test_training_tracks_params_metrics_dataset_and_code(users, trained, model):
    v = users["viewer"]
    detail = v.ok("GET", f"/catalog/tables/{FEATURES.replace('.', '/')}")
    snapshots = {s["snapshot_id"] for s in detail["snapshots"]}
    for family, t in trained.items():
        run = v.ok("GET", f"/ml/runs/{t['mlflow_run_id']}")
        assert run["status"] == "FINISHED"
        assert run["params"]["model_family"] == family and run["params"]["feature_table"] == FEATURES
        assert run["params"]["feature_snapshot_id"] in snapshots
        assert run["params"]["embargo"] == "5" and run["params"]["seed"] == "42"
        for m in ("test_ic_mean", "test_rmse", "test_hit_rate", "train_ic_mean", "test_ic_periods"):
            assert run["metrics"].get(m) is not None, m
        assert run["metrics"]["test_ic_periods"] > 5  # IC is computed per date
        assert any(k.startswith("test_ic_") for k in run["metrics"])
        ds = {d["context"]: d for d in run["datasets"]}
        assert {"training", "evaluation"} <= set(ds)
        assert ds["training"]["source_type"] == "iceberg"
        src = json.loads(ds["training"]["source"])
        assert src["table"] == FEATURES and str(src["snapshot_id"]) == run["params"]["feature_snapshot_id"]
        tags = run["tags"]
        assert len(tags["olh.code_sha256"]) == 64 and tags["olh.run_id"] == t["run"]["id"]
        assert len(tags["olh.test_predictions_sha256"]) == 64
        if "mlflow.source.git.commit" in tags:  # set when the image was built from a git checkout
            assert len(tags["mlflow.source.git.commit"]) >= 7
    # the run's lineage links the features to the registered model version
    g = v.ok("GET", f"/catalog/tables/{FEATURES.replace('.', '/')}/lineage")
    assert any(e["source"] == FEATURES and e["target"].startswith(f"models:/{model}/") for e in g["edges"]), g


def test_compare_two_families(users, trained):
    ids = ",".join(t["mlflow_run_id"] for t in trained.values())
    c = users["viewer"].ok("GET", "/ml/runs/compare", params={"ids": ids})
    assert [r["run_id"] for r in c["runs"]] == ids.split(",")
    assert "model_family" in c["differing_params"]
    assert {"test_ic_mean", "test_rmse", "test_hit_rate"} <= set(c["metrics"])
    assert c["runs"][0]["metrics"]["test_rmse"] != c["runs"][1]["metrics"]["test_rmse"]
    assert users["viewer"].get("/ml/runs/compare", params={"ids": "not-a-run"}).status_code == 422


def test_versions_registered_as_challenger(users, trained, model):
    m = users["viewer"].ok("GET", f"/ml/models/{model}")
    versions = {v["version"]: v for v in m["versions"]}
    assert sorted(versions) == [1, 2]
    assert m["aliases"] == {"challenger": "2"}
    assert versions[1]["run_id"] == trained["lightgbm"]["mlflow_run_id"]
    assert versions[2]["run_id"] == trained["sklearn-linear"]["mlflow_run_id"]
    for v in versions.values():
        assert v["status"] == "READY" and v["tags"]["olh.feature_table"] == FEATURES
        assert v["tags"]["olh.feature_snapshot_id"] == v["params"]["feature_snapshot_id"]
    listed = [x["name"] for x in users["viewer"].ok("GET", "/ml/models")]
    assert model in listed
    assert any(e["name"] == model for e in users["viewer"].ok("GET", "/ml/experiments"))


def test_training_snapshot_is_tagged_so_expiry_keeps_it(trained, model):
    from .test_09_dashboards_maintenance import writer_catalog

    snap = int(trained["lightgbm"]["feature_snapshot_id"])
    with writer_catalog() as cat:
        refs = cat.load_table(FEATURES).metadata.refs
    assert refs[f"ml_{model}_v1"].snapshot_id == snap


def test_training_requires_engineer(users, model):
    for role in ("viewer", "analyst"):
        r = users[role].post("/pipelines/train_tabular/runs", json={"params": {"model_name": model}})
        assert r.status_code == 403, (role, r.text)


# --- promotion --------------------------------------------------------------------------------------------------
def test_promotion_is_engineer_only_and_audited(users, trained, model):
    for role in ("viewer", "analyst"):
        r = users[role].post(f"/ml/models/{model}/promote", json={"version": 1})
        assert r.status_code == 403, (role, r.text)
    out = users["engineer"].ok("POST", f"/ml/models/{model}/promote", json={"version": 1, "reason": "e2e"})
    assert out == {"name": model, "alias": "champion", "version": 1, "previous_version": None}
    m = users["viewer"].ok("GET", f"/ml/models/{model}")
    assert m["aliases"] == {"challenger": "2", "champion": "1"}
    v1 = next(v for v in m["versions"] if v["version"] == 1)
    assert v1["tags"]["olh.promoted_to_champion_by"] == users["engineer"].ok("GET", "/auth/me")["username"]
    audit = users["admin"].ok("GET", "/audit", params={"limit": 500})
    ev = [a for a in audit if a["action"] == "ml.promote" and a["resource"] == f"model {model}"]
    assert ev and ev[0]["outcome"] == "allowed" and ev[0]["detail"].startswith("champion: v- -> v1")
    assert users["engineer"].post(f"/ml/models/{model}/promote", json={"version": 99}).status_code == 404


# --- batch inference --------------------------------------------------------------------------------------------
def test_batch_inference_appends_predictions_with_model_version(users, trained, model):
    eng = users["engineer"]
    snap = trained["lightgbm"]["feature_snapshot_id"]
    run = run_ok(eng, "batch_inference", {"model_name": model, "snapshot_id": int(snap)})
    out = message(run)
    assert out["model_version"] == 1 and out["table"] == f"gld_ml.predictions_{model}"
    a = users["analyst"]
    (n_features,) = sql(a, f"SELECT count(*) FROM lakehouse.{FEATURES} AT (VERSION => {snap})")[0]
    rows = sql(
        a,
        "SELECT count(*), count(DISTINCT model_version), min(model_version), min(model_alias), "
        "min(model_run_id), min(feature_snapshot_id), count(prediction), min(scored_at) IS NOT NULL "
        f"FROM lakehouse.gld_ml.predictions_{model} WHERE olh_run_id = '{run['id']}'",
    )[0]
    assert rows[0] == n_features == out["rows"] > 0
    assert rows[1:6] == [1, 1, "champion", trained["lightgbm"]["mlflow_run_id"], int(snap)]
    assert rows[6] == rows[0] and rows[7] is True
    g = users["viewer"].ok("GET", f"/catalog/tables/gld_ml/predictions_{model}/lineage")
    edges = {(e["source"], e["target"]) for e in g["edges"]}
    assert (FEATURES, f"gld_ml.predictions_{model}") in edges
    assert (f"models:/{model}/1", f"gld_ml.predictions_{model}") in edges
    for role in ("viewer", "analyst"):
        assert users[role].post("/pipelines/batch_inference/runs", json={"params": {}}).status_code == 403


# --- online serving (ADR-0036) ---------------------------------------------------------------------------------
def test_online_predictions_match_batch_inference(users, trained, model):
    a = users["analyst"]
    snap = int(trained["lightgbm"]["feature_snapshot_id"])
    batch = sql(
        a,
        f"SELECT symbol, CAST(trade_date AS VARCHAR), prediction FROM lakehouse.gld_ml.predictions_{model} "
        "WHERE model_version = 1 ORDER BY trade_date DESC, symbol LIMIT 3",
    )
    assert len(batch) == 3
    # lookup: newest features per entity at the batch row's date, read by the platform as the caller
    day = batch[0][1]
    syms = [r[0] for r in batch if r[1] == day]
    out = a.ok("POST", f"/ml/models/{model}/predict", json={"lookup": {"entities": syms, "as_of": day}})
    assert out["version"] == 1 and out["alias"] == "champion" and out["feature_table"] == FEATURES
    assert [p["symbol"] for p in out["predictions"]] == sorted(syms)
    current = a.ok("GET", f"/catalog/tables/{FEATURES.replace('.', '/')}")["current_snapshot_id"]
    want = {r[0]: r[2] for r in batch if r[1] == day}
    if int(current) == snap:  # same data as the batch run: identical predictions
        for p in out["predictions"]:
            assert p["trade_date"] == day and p["prediction"] == pytest.approx(want[p["symbol"]], rel=1e-9)

    # instances: the exact feature values of the batch rows (at the batch snapshot) give the batch predictions
    feats = out["features"]
    cols = ", ".join(feats)
    keys = " OR ".join(f"(symbol = '{r[0]}' AND trade_date = DATE '{r[1]}')" for r in batch)
    rows = sql(
        a,
        f"SELECT symbol, CAST(trade_date AS VARCHAR), {cols} FROM lakehouse.{FEATURES} AT (VERSION => {snap}) "
        f"WHERE {keys} ORDER BY trade_date DESC, symbol",
    )
    instances = [dict(zip(feats, r[2:], strict=True)) for r in rows]
    got = a.ok("POST", f"/ml/models/{model}/predict", json={"version": 1, "instances": instances})
    assert got["alias"] is None
    assert [p["prediction"] for p in got["predictions"]] == pytest.approx([r[2] for r in batch], rel=1e-9)

    # roles, unknown alias, bad input; every call is audited
    assert users["viewer"].post(f"/ml/models/{model}/predict", json={"instances": instances}).status_code == 403
    assert a.post(f"/ml/models/{model}/predict", json={"alias": "nosuch", "instances": instances}).status_code == 404
    bad = a.post(f"/ml/models/{model}/predict", json={"version": 1, "instances": [{"x": 1}]})
    assert bad.status_code == 422 and "lacks features" in bad.text
    audit = [e for e in users["admin"].ok("GET", "/audit", params={"limit": 200}) if e["action"] == "ml.predict"]
    assert any(e["outcome"] == "allowed" and e["resource"] == f"model {model}" for e in audit)


# --- reproducibility --------------------------------------------------------------------------------------------
def test_retraining_on_the_same_snapshot_reproduces_metrics_and_predictions(users, trained, model, suffix):
    eng, first = users["engineer"], trained["lightgbm"]
    snap = int(first["feature_snapshot_id"])
    again = message(
        run_ok(
            eng,
            "train_tabular",
            {
                "model_name": model,
                "model_family": "lightgbm",
                "hyperparams": json.dumps({"num_boost_round": 60, "num_leaves": 15}),
                "embargo": 5,
                "seed": 42,
                "snapshot_id": snap,
                "register": False,
            },
        )
    )
    a = users["viewer"].ok("GET", f"/ml/runs/{first['mlflow_run_id']}")
    b = users["viewer"].ok("GET", f"/ml/runs/{again['mlflow_run_id']}")
    assert a["run_id"] != b["run_id"]
    assert b["params"]["feature_snapshot_id"] == str(snap)
    assert a["metrics"] == b["metrics"]
    assert a["tags"]["olh.test_predictions_sha256"] == b["tags"]["olh.test_predictions_sha256"]
    assert a["tags"]["olh.code_sha256"] == b["tags"]["olh.code_sha256"]
    assert again["model_version"] is None  # register=False leaves the registry alone
    assert sorted(v["version"] for v in users["viewer"].ok("GET", f"/ml/models/{model}")["versions"]) == [1, 2]

    # scoring the same snapshot twice with the same version gives identical predictions
    table = f"gld_ml.repro_{suffix}"
    runs = [
        run_ok(eng, "batch_inference", {"model_name": model, "version": 1, "snapshot_id": snap, "output_table": table})
        for _ in range(2)
    ]
    digests = [
        sql(
            users["analyst"],
            "SELECT md5(string_agg(symbol || ':' || CAST(trade_date AS VARCHAR) || ':' || CAST(prediction AS VARCHAR), "
            "',' "
            f"ORDER BY symbol, trade_date)) FROM lakehouse.{table} WHERE olh_run_id = '{r['id']}'",
        )[0][0]
        for r in runs
    ]
    assert digests[0] and digests[0] == digests[1]


# --- MLflow UI on the ML origin ---------------------------------------------------------------------------------
def test_mlflow_ui_requires_a_platform_session():
    for path in ("/mlflow/", "/mlflow/ajax-api/2.0/mlflow/experiments/search?max_results=1", "/mlflow/health"):
        assert ml("GET", path).status_code == 401, path
    assert ml("GET", "/mlflow/", "forged.token.value").status_code == 401
    r = ml("POST", "/mlflow/ajax-api/2.0/mlflow/experiments/create", json={"name": "anon"})
    assert r.status_code == 401


def test_platform_tokens_do_not_open_mlflow_and_ui_tokens_do_not_open_the_api(users):
    bearer = users["admin"].c.headers["Authorization"]
    assert ml("GET", "/mlflow/", headers={"Authorization": bearer}).status_code == 401
    cookie = ui_cookie(users["viewer"])
    r = httpx.get(f"{API}/auth/me", headers={"Authorization": f"Bearer {cookie}"}, timeout=30)
    assert r.status_code == 401


def test_viewer_reads_mlflow_but_cannot_write(users, trained, model):
    cookie = ui_cookie(users["viewer"])
    assert ml("GET", "/mlflow/", cookie).status_code == 200
    r = ml("GET", f"/mlflow/ajax-api/2.0/mlflow/registered-models/get?name={model}", cookie)
    assert r.status_code == 200 and r.json()["registered_model"]["name"] == model
    r = ml("POST", "/mlflow/ajax-api/2.0/mlflow/runs/search", cookie, json={"experiment_ids": ["0"]})
    assert r.status_code == 200
    writes = [
        ("POST", "/mlflow/ajax-api/2.0/mlflow/experiments/create", {"name": "viewer-write"}),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/registered-models/alias", {"name": model, "alias": "x", "version": "1"}),
        ("POST", "/mlflow/ajax-api/2.0/mlflow/runs/delete", {"run_id": trained["lightgbm"]["mlflow_run_id"]}),
        ("DELETE", "/mlflow/ajax-api/2.0/mlflow/registered-models/delete", {"name": model}),
    ]
    for method, path, body in writes:
        assert ml(method, path, cookie, json=body).status_code == 403, path
    m = users["viewer"].ok("GET", f"/ml/models/{model}")
    assert "x" not in m["aliases"]  # nothing reached MLflow
    audit = users["admin"].ok("GET", "/audit", params={"limit": 500})
    assert any(
        a["action"] == "ml.ui" and a["outcome"] == "denied" and "write requires engineer" in a["detail"] for a in audit
    )


def test_engineer_writes_through_the_ml_origin_and_external_features_are_denied(users, suffix):
    cookie = ui_cookie(users["engineer"])
    r = ml("POST", "/mlflow/ajax-api/2.0/mlflow/experiments/create", cookie, json={"name": f"e2e-ui-{suffix}"})
    assert r.status_code == 200, r.text
    for path in ("/mlflow/ajax-api/3.0/mlflow/gateway/endpoints", "/mlflow/ajax-api/3.0/mlflow/secrets/list"):
        assert ml("GET", path, ui_cookie(users["admin"])).status_code == 403, path
    # artifacts are proxied by the server (--serve-artifacts); the browser never gets storage credentials
    r = ml("GET", "/mlflow/ajax-api/2.0/mlflow-artifacts/artifacts", cookie)
    assert r.status_code == 200
    # nothing outside /mlflow/ on the ML origin
    assert ml("GET", "/api/auth/me", cookie).status_code in (403, 404)
    assert ml("GET", "/ajax-api/2.0/mlflow/experiments/search", cookie).status_code in (403, 404)


def test_security_headers_on_the_ml_origin(users):
    r = ml("GET", "/mlflow/", ui_cookie(users["viewer"]))
    assert r.headers.get("x-frame-options", "").upper() == "DENY"
    assert r.headers.get("x-content-type-options") == "nosniff"  # once: MLflow's copy is replaced
    assert r.headers.get("cache-control") == "no-store"
    assert "content-security-policy" in r.headers


# --- artifact storage -------------------------------------------------------------------------------------------
def _s3(**kw) -> fs.S3FileSystem:
    return fs.S3FileSystem(endpoint_override=S3, scheme="http", region="us-east-1", **kw)


def test_artifacts_live_under_the_mlflow_prefix_with_a_scoped_identity(users, trained, model):
    exp = next(e for e in users["viewer"].ok("GET", "/ml/experiments") if e["name"] == model)
    assert exp["artifact_location"] == f"mlflow-artifacts:/{exp['experiment_id']}"
    scoped = _s3(access_key="olh-mlflow", secret_key=os.environ["OLH_MLFLOW_S3_SECRET"])
    files = scoped.get_file_info(fs.FileSelector(f"lakehouse/mlflow/{exp['experiment_id']}", recursive=True))
    names = [f.path for f in files]
    assert any(p.endswith("/MLmodel") for p in names), names[:20]
    assert any(p.endswith(".txt") or p.endswith(".json") for p in names)
    # the server's identity is confined to the prefix: no warehouse, no other buckets
    with pytest.raises(OSError, match=DENIED):
        scoped.get_file_info(fs.FileSelector("lakehouse/warehouse", recursive=False))
    with pytest.raises(OSError, match=DENIED):
        with scoped.open_output_stream("lakehouse/warehouse/injected.txt") as f:
            f.write(b"x")
    with pytest.raises(OSError, match=DENIED):
        scoped.get_file_info(fs.FileSelector("", recursive=False))
    # and nothing is world-readable
    model_file = next(p for p in names if p.endswith("/MLmodel"))
    with pytest.raises(OSError, match=DENIED):
        _s3(anonymous=True).get_file_info(fs.FileSelector(f"lakehouse/mlflow/{exp['experiment_id']}"))
    with pytest.raises(OSError, match=DENIED):
        with _s3(anonymous=True).open_input_stream(model_file) as f:
            f.read()
    r = httpx.get(f"http://{S3}/{model_file}", timeout=30)
    assert r.status_code == 403


# --- notebook template ------------------------------------------------------------------------------------------
def test_train_and_compare_template_runs_as_a_viewer(users, trained, suffix):
    project = f"ml-e2e-{suffix}"
    users["engineer"].ok("POST", "/projects", json={"name": project, "description": "ml e2e"})
    users["engineer"].ok("POST", f"/notebooks/{project}", json={"name": "compare", "template": "train-and-compare"})
    res = users["viewer"].ok("POST", f"/notebooks/{project}/compare/run", json={"timeout_s": 240})
    assert res["ok"] is True, (res.get("error"), res.get("traceback"), res.get("log"))
    assert res["values"]["n_models"] >= 1 and res["values"]["n_versions"] >= 2
    assert res["values"]["user"] == res["user"]


# --- PyTorch (ADR-0040) -------------------------------------------------------------------------------------------
def test_pytorch_family_trains_reproducibly_registers_and_serves(users, suffix, admin):
    eng, a = users["engineer"], users["analyst"]
    st = admin.ok("GET", "/ml/status")["compute"]
    assert st["torch"] and st["torch"].startswith("2.")
    name = f"e2e_torch_{suffix}"
    params = {
        "model_name": name,
        "model_family": "pytorch-mlp",
        "hyperparams": json.dumps({"epochs": 20, "hidden_units": 16}),
        "embargo": 5,
        "seed": 7,
    }
    first = message(run_ok(eng, "train_tabular", params))
    run = a.ok("GET", f"/ml/runs/{first['mlflow_run_id']}")
    assert run["params"]["model_family"] == "pytorch-mlp" and run["params"]["hp_device"] == "auto"
    assert run["params"]["train_device"] == ("cuda" if st["cuda_available"] else "cpu")
    assert run["params"]["lib_torch"].split("+")[0] == st["torch"].split("+")[0]
    if not st["cuda_available"]:  # bit-identical on CPU
        again = message(run_ok(eng, "train_tabular", params))
        runs = [a.ok("GET", f"/ml/runs/{x['mlflow_run_id']}") for x in (first, again)]
        assert runs[0]["tags"]["olh.test_predictions_sha256"] == runs[1]["tags"]["olh.test_predictions_sha256"]
    # The registered model (a model from code: weights and JSON, no pickle) loads and serves online.
    snap = int(first["feature_snapshot_id"])
    feats = run["params"]["features"].split(",")
    rows = sql(
        a,
        f"SELECT {', '.join(feats)} FROM lakehouse.{FEATURES} AT (VERSION => {snap}) "
        "ORDER BY trade_date DESC, symbol LIMIT 3",
    )
    instances = [dict(zip(feats, r, strict=True)) for r in rows]
    body = {"version": first["model_version"], "instances": instances}
    got = a.ok("POST", f"/ml/models/{name}/predict", json=body)
    preds = [p["prediction"] for p in got["predictions"]]
    assert len(preds) == 3 and all(isinstance(x, float) for x in preds)
    assert [p["prediction"] for p in a.ok("POST", f"/ml/models/{name}/predict", json=body)["predictions"]] == preds
