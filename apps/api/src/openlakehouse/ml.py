"""MLflow integration of the control plane (ADR-0022).

* :class:`MlflowRest`: a small client of MLflow's REST API on the internal ``ml`` network. The API summarises
  experiments, runs and registered models from MLflow on request and keeps no copy of MLflow's data.
* :func:`mlflow_access`: the method/path rules nginx enforces (through ``/api/ml/mlflow-auth``) on browser
  requests to the MLflow UI: viewers and analysts read, engineers and admins also write, and endpoints that
  would make MLflow call external services (AI gateway, secrets, assistant) are denied to everyone.
"""

from __future__ import annotations

import math
import re
from typing import Any, Literal

import httpx
from fastapi import HTTPException

from .config import get_settings

COOKIE = "olh_ml"
COOKIE_PATH = "/mlflow"
UI_PREFIX = "/mlflow"
API = "/api/2.0/mlflow"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,127}$")

# Metrics shown in model/run summaries (others stay available in MLflow).
KEY_METRICS = (
    "test_auc",
    "test_top10_capture",
    "test_avg_precision",
    "test_base_rate",
    "test_accuracy",
    "test_most_common",
    "test_mean_recall",
    "test_ic_mean",
    "test_ic_ir",
    "test_rmse",
    "test_hit_rate",
    "test_r2",
    "train_ic_mean",
    "train_rmse",
)
KEY_PARAMS = (
    "model_family",
    "feature_table",
    "feature_snapshot_id",
    "target",
    "task",
    "features",
    "where",
    "n_features",
    "embargo",
    "seed",
    "n_train",
    "n_test",
    "test_start",
    "test_end",
)

# POST endpoints of MLflow that only read (searches; the UI's GraphQL schema has search fields only).
_READ_POSTS = (
    "/runs/search",
    "/experiments/search",
    "/experiments/search-datasets",
    "/logged-models/search",
    "/registered-models/get-latest-versions",
    "/datasets/search",
    "/traces/search",
    "/issues/search",
    "/traces/calculate-filter-correlation",
    "/graphql",
)
# Never proxied: features that make the server call out (LLM gateway, prompt optimisation, assistant), store
# third-party secrets, or send telemetry.
_DENIED = ("/gateway", "gateway-proxy", "/secrets", "/assistant", "/prompt-optimization", "ui-telemetry", "promptlab")


def mlflow_access(method: str, uri: str) -> Literal["read", "write", "deny"]:
    """Classify a browser request to the MLflow origin: ``read`` (viewer+), ``write`` (engineer+) or ``deny``."""
    path = uri.split("?", 1)[0].split("#", 1)[0]
    if not (path == UI_PREFIX or path.startswith(UI_PREFIX + "/")) or ".." in path or "%2e" in path.lower():
        return "deny"
    low = path.lower()
    if any(d in low for d in _DENIED):
        return "deny"
    m = method.upper()
    if m in ("GET", "HEAD", "OPTIONS"):
        return "read"
    if m == "POST" and any(low.endswith(r) for r in _READ_POSTS):
        return "read"
    return "write"


class MlflowRest:
    def __init__(self, timeout: float | None = None) -> None:
        s = get_settings()
        if not s.mlflow_tracking_uri:
            raise HTTPException(503, "MLflow is not configured in this deployment (OLH_MLFLOW_TRACKING_URI)")
        self.base = s.mlflow_tracking_uri.rstrip("/")
        self.timeout = timeout or s.mlflow_timeout_s

    def call(self, method: str, path: str, **kw: Any) -> dict[str, Any]:
        try:
            r = httpx.request(method, f"{self.base}{API}{path}", timeout=self.timeout, **kw)
        except httpx.HTTPError as e:
            raise HTTPException(503, f"MLflow unavailable: {type(e).__name__}") from None
        if r.status_code >= 400:
            try:
                body = r.json()
                detail = body.get("message") or body.get("error_code") or r.text
                code = body.get("error_code", "")
            except ValueError:
                detail, code = r.text, ""
            status = 404 if code == "RESOURCE_DOES_NOT_EXIST" else 422 if code == "INVALID_PARAMETER_VALUE" else 502
            raise HTTPException(status, f"MLflow: {str(detail)[:500]}")
        return r.json() if r.content else {}

    # --- reads ----------------------------------------------------------------------------------------------
    def experiments(self, max_results: int = 200) -> list[dict[str, Any]]:
        out = self.call("GET", "/experiments/search", params={"max_results": max_results})
        return out.get("experiments", [])

    def search_runs(
        self, experiment_ids: list[str], filter_: str = "", max_results: int = 100, order_by: list[str] | None = None
    ) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"experiment_ids": experiment_ids, "max_results": max_results}
        if filter_:
            body["filter"] = filter_
        body["order_by"] = order_by or ["attributes.start_time DESC"]
        return self.call("POST", "/runs/search", json=body).get("runs", [])

    def run(self, run_id: str) -> dict[str, Any]:
        return self.call("GET", "/runs/get", params={"run_id": run_id})["run"]

    def registered_models(self, max_results: int = 200) -> list[dict[str, Any]]:
        return self.call("GET", "/registered-models/search", params={"max_results": max_results}).get(
            "registered_models", []
        )

    def registered_model(self, name: str) -> dict[str, Any]:
        return self.call("GET", "/registered-models/get", params={"name": name})["registered_model"]

    def versions(self, name: str, max_results: int = 200) -> list[dict[str, Any]]:
        escaped = name.replace("'", "\\'")
        out = self.call(
            "GET", "/model-versions/search", params={"filter": f"name='{escaped}'", "max_results": max_results}
        )
        return out.get("model_versions", [])

    def version(self, name: str, version: str) -> dict[str, Any]:
        return self.call("GET", "/model-versions/get", params={"name": name, "version": version})["model_version"]

    # --- writes ---------------------------------------------------------------------------------------------
    def set_alias(self, name: str, alias: str, version: str) -> None:
        self.call("POST", "/registered-models/alias", json={"name": name, "alias": alias, "version": version})

    def set_version_tag(self, name: str, version: str, key: str, value: str) -> None:
        self.call(
            "POST", "/model-versions/set-tag", json={"name": name, "version": version, "key": key, "value": value}
        )

    def health(self) -> dict[str, Any]:
        s = get_settings()
        out: dict[str, Any] = {
            "configured": bool(s.mlflow_tracking_uri),
            "reachable": None,
            "version": None,
            "error": None,
        }
        if not s.mlflow_tracking_uri:
            return out
        try:
            r = httpx.get(f"{self.base}/version", timeout=3)
            out["reachable"] = r.status_code == 200
            out["version"] = r.text.strip()[:40] if r.status_code == 200 else None
            if r.status_code != 200:
                out["error"] = f"HTTP {r.status_code}"
        except httpx.HTTPError as e:
            out["reachable"], out["error"] = False, f"{type(e).__name__}: {e}"[:300]
        return out


def mlflow_health() -> dict[str, Any]:
    s = get_settings()
    if not s.mlflow_tracking_uri:
        return {"configured": False, "reachable": None, "version": None, "error": None}
    return MlflowRest(timeout=3).health()


# --- summaries ------------------------------------------------------------------------------------------------
def _kv(items: list[dict[str, Any]] | None) -> dict[str, Any]:
    return {i["key"]: i.get("value") for i in items or []}


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def run_summary(run: dict[str, Any], all_metrics: bool = False) -> dict[str, Any]:
    info, data = run.get("info", {}), run.get("data", {})
    metrics = {m["key"]: _num(m.get("value")) for m in data.get("metrics", [])}
    params = _kv(data.get("params"))
    tags = _kv(data.get("tags"))
    datasets = []
    for di in (run.get("inputs") or {}).get("dataset_inputs", []) or []:
        ds = di.get("dataset", {})
        datasets.append(
            {
                "name": ds.get("name"),
                "digest": ds.get("digest"),
                "source_type": ds.get("source_type"),
                "source": ds.get("source"),
                "context": _kv(di.get("tags")).get("mlflow.data.context"),
            }
        )
    return {
        "run_id": info.get("run_id"),
        "run_name": info.get("run_name"),
        "experiment_id": info.get("experiment_id"),
        "status": info.get("status"),
        "start_time": info.get("start_time"),
        "end_time": info.get("end_time"),
        "metrics": metrics if all_metrics else {k: metrics[k] for k in KEY_METRICS if k in metrics},
        "params": params if all_metrics else {k: params[k] for k in KEY_PARAMS if k in params},
        "tags": {k: v for k, v in tags.items() if k.startswith("olh.") or k == "mlflow.source.git.commit"},
        "datasets": datasets,
    }


def model_summary(rest: MlflowRest, name: str, with_runs: bool = True) -> dict[str, Any]:
    rm = rest.registered_model(name)
    aliases = {a["alias"]: a["version"] for a in rm.get("aliases", []) or []}
    by_version: dict[str, list[str]] = {}
    for a, v in aliases.items():
        by_version.setdefault(str(v), []).append(a)
    versions = []
    for mv in sorted(rest.versions(name), key=lambda v: int(v["version"]), reverse=True):
        item: dict[str, Any] = {
            "version": int(mv["version"]),
            "aliases": sorted(by_version.get(str(mv["version"]), [])),
            "status": mv.get("status"),
            "run_id": mv.get("run_id"),
            "created_at": mv.get("creation_timestamp"),
            "description": mv.get("description"),
            "tags": _kv(mv.get("tags")),
            "metrics": {},
            "params": {},
            "experiment_id": None,
        }
        if with_runs and mv.get("run_id"):
            try:
                r = run_summary(rest.run(mv["run_id"]))
                item["metrics"], item["params"] = r["metrics"], r["params"]
                item["experiment_id"] = r["experiment_id"]
            except HTTPException:
                pass
        versions.append(item)
    return {
        "name": rm["name"],
        "description": rm.get("description"),
        "created_at": rm.get("creation_timestamp"),
        "updated_at": rm.get("last_updated_timestamp"),
        "aliases": aliases,
        "tags": _kv(rm.get("tags")),
        "versions": versions,
    }
