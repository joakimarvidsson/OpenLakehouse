from __future__ import annotations

import io
import os
import re
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")


PROJECT_FILE = "openlakehouse.json"
_NAME = r"[^/\\:\x00-\x1f.][^/\\:\x00-\x1f]*"
_PROJECT_PATH = re.compile(
    rf"openlakehouse\.json|models/{_NAME}\.(sql|json)|dashboards/{_NAME}/({_NAME}\.sql|dashboard\.json)|notebooks/{_NAME}\.py"
)


def read_project_folder(root: Path) -> dict[str, str]:
    """The files of a project in ``root`` by path; anything else there, such as ``.git``, is not read."""
    if not (root / PROJECT_FILE).is_file():
        raise FileNotFoundError(f"{root / PROJECT_FILE} not found: choose the folder that contains it")
    found = [root / PROJECT_FILE]
    for pattern in (
        "models/*.sql",
        "models/*.json",
        "dashboards/*/*.sql",
        "dashboards/*/dashboard.json",
        "notebooks/*.py",
    ):
        found += sorted(root.glob(pattern))
    return {f.relative_to(root).as_posix(): f.read_bytes().decode("utf-8") for f in found}


def _seg(value: str) -> str:
    return quote(value, safe="")


def _token_from_env() -> str | None:
    tok = os.environ.get("OLH_TOKEN")
    if tok:
        return tok.strip()
    path = os.environ.get("OLH_TOKEN_FILE")
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read().strip() or None
    return None


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


@dataclass
class QueryResult:
    query_id: str
    columns: list[dict[str, str]]
    rows: list[list[Any]]
    row_count: int
    truncated: bool
    elapsed_ms: int

    def to_dicts(self) -> list[dict[str, Any]]:
        names = [c["name"] for c in self.columns]
        return [dict(zip(names, r, strict=True)) for r in self.rows]

    def to_pandas(self):  # pragma: no cover - optional dependency
        import pandas as pd

        return pd.DataFrame(self.rows, columns=[c["name"] for c in self.columns])


class Client:
    """Thin, typed-ish wrapper over the REST API. Base URL may point at the web UI (which proxies
    ``/api``) or directly at the API service. Credentials default to OLH_TOKEN, then OLH_TOKEN_FILE,
    then OLH_USER / OLH_PASSWORD."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        username: str | None = None,
        password: str | None = None,
        token: str | None = None,
        timeout: float = 300.0,
    ) -> None:
        base = (base_url or os.environ.get("OLH_URL", "http://127.0.0.1:8080")).rstrip("/")
        self._http = httpx.Client(base_url=f"{base}/api", timeout=timeout)
        if token is None and not (username or password):
            token = _token_from_env()
        if token is None:
            username = username or os.environ.get("OLH_USER")
            password = password or os.environ.get("OLH_PASSWORD")
            if not (username and password):
                raise ValueError("provide token or username/password (or OLH_USER/OLH_PASSWORD)")
            token = self._request("POST", "/auth/login", json={"username": username, "password": password}, auth=False)[
                "access_token"
            ]
        self._http.headers["Authorization"] = f"Bearer {token}"

    @classmethod
    def from_env(cls, **kw: Any) -> Client:
        """Client from OLH_URL plus OLH_TOKEN / OLH_TOKEN_FILE / OLH_USER+OLH_PASSWORD."""
        return cls(**kw)

    def _request(self, method: str, path: str, auth: bool = True, raw: bool = False, **kw: Any) -> Any:
        r = self._http.request(method, path, **kw)
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ApiError(r.status_code, str(detail))
        if raw:
            return r
        return r.json() if r.content else None

    def whoami(self) -> dict[str, Any]:
        """The user this client acts as (``GET /auth/me``)."""
        return self._request("GET", "/auth/me")

    # --- catalog ---
    def namespaces(self) -> list[dict[str, Any]]:
        return self._request("GET", "/catalog/namespaces")

    def tables(self, namespace: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/catalog/namespaces/{namespace}/tables")

    def table(self, namespace: str, name: str) -> dict[str, Any]:
        return self._request("GET", f"/catalog/tables/{namespace}/{name}")

    # --- sql ---
    def sql(self, query: str, limit: int = 1000, engine: str = "duckdb") -> QueryResult:
        body = self._request(
            "POST",
            "/sql/execute",
            json={"sql": query, "limit": limit, "engine": engine, "query_id": uuid.uuid4().hex},
        )
        return QueryResult(
            body["query_id"], body["columns"], body["rows"], body["row_count"], body["truncated"], body["elapsed_ms"]
        )

    def sql_arrow(self, query: str):
        """Full result as a pyarrow.Table (via Parquet export; no row cap besides the server's export limit)."""
        import pyarrow.parquet as pq

        r = self._request("POST", "/sql/export", json={"sql": query, "format": "parquet"}, raw=True)
        return pq.read_table(io.BytesIO(r.content))

    def read_table(self, namespace: str, name: str, limit: int | None = None):
        """A table as a pyarrow.Table, read through the API with this client's identity and role (the API's
        read path: reader catalog principal + vended read-only credentials for non-engineers)."""
        for part in (namespace, name):
            if not _IDENT.fullmatch(part):
                raise ValueError(f"invalid identifier {part!r}")
        q = f"SELECT * FROM lakehouse.{namespace}.{name}"
        if limit is not None:
            q += f" LIMIT {int(limit)}"
        return self.sql_arrow(q)

    # --- notebooks (ADR-0019) ---
    def notebooks(self, project: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/notebooks/{_seg(project)}")

    def notebook(self, project: str, name: str) -> dict[str, Any]:
        return self._request("GET", f"/notebooks/{_seg(project)}/{_seg(name)}")

    def create_notebook(self, project: str, name: str, template: str = "gold-features") -> dict[str, Any]:
        return self._request("POST", f"/notebooks/{_seg(project)}", json={"name": name, "template": template})

    def save_notebook(self, project: str, name: str, source: str) -> dict[str, Any]:
        return self._request("PUT", f"/notebooks/{_seg(project)}/{_seg(name)}", json={"source": source})

    def delete_notebook(self, project: str, name: str) -> None:
        self._request("DELETE", f"/notebooks/{_seg(project)}/{_seg(name)}")

    def run_notebook(self, project: str, name: str, timeout_s: int | None = None) -> dict[str, Any]:
        """Execute a stored notebook headlessly in the notebook container, as this client's user."""
        body = {"timeout_s": timeout_s} if timeout_s else {}
        return self._request("POST", f"/notebooks/{_seg(project)}/{_seg(name)}/run", json=body)

    # --- machine learning (ADR-0022) ---
    def ml_status(self) -> dict[str, Any]:
        return self._request("GET", "/ml/status")

    def ml_models(self) -> list[dict[str, Any]]:
        """Registered models with versions, aliases and key test metrics (summarised from MLflow)."""
        return self._request("GET", "/ml/models")

    def ml_model(self, name: str) -> dict[str, Any]:
        return self._request("GET", f"/ml/models/{_seg(name)}")

    def ml_experiments(self) -> list[dict[str, Any]]:
        return self._request("GET", "/ml/experiments")

    def ml_runs(self, experiment_id: str, limit: int = 100) -> list[dict[str, Any]]:
        return self._request("GET", f"/ml/experiments/{_seg(experiment_id)}/runs", params={"limit": limit})

    def ml_run(self, run_id: str) -> dict[str, Any]:
        return self._request("GET", f"/ml/runs/{_seg(run_id)}")

    def ml_compare(self, run_ids: list[str]) -> dict[str, Any]:
        """Metrics and parameters of MLflow runs side by side (``differing_params`` lists what changed)."""
        return self._request("GET", "/ml/runs/compare", params={"ids": ",".join(run_ids)})

    def ml_promote(self, name: str, version: int, alias: str = "champion", reason: str | None = None) -> dict[str, Any]:
        """Point ``alias`` at ``version`` (engineer+, workspace session tokens only; audited)."""
        body: dict[str, Any] = {"version": version, "alias": alias}
        if reason:
            body["reason"] = reason
        return self._request("POST", f"/ml/models/{_seg(name)}/promote", json=body)

    def train(self, wait: bool = True, timeout_s: float = 3600, **params: Any) -> dict[str, Any]:
        """Run the ``train_tabular`` pipeline (engineer+) with ``params`` (feature_table, target, model_family,
        hyperparams, ...); hyperparams may be a dict."""
        if isinstance(params.get("hyperparams"), dict):
            import json

            params["hyperparams"] = json.dumps(params["hyperparams"])
        return self.run_pipeline("train_tabular", params, wait=wait, timeout_s=timeout_s)

    def batch_inference(self, model_name: str, wait: bool = True, timeout_s: float = 3600, **params: Any):
        """Run the ``batch_inference`` pipeline (default alias ``champion``) for ``model_name``."""
        return self.run_pipeline(
            "batch_inference", {"model_name": model_name, **params}, wait=wait, timeout_s=timeout_s
        )

    def check_model(self, model_name: str, wait: bool = True, timeout_s: float = 3600, **params: Any):
        """Run the ``check_model`` pipeline: how ``model_name`` does on rows newer than all it has seen."""
        return self.run_pipeline("check_model", {"model_name": model_name, **params}, wait=wait, timeout_s=timeout_s)

    def ask_model(self, model_name: str, version: int | None = None, **case: Any) -> dict[str, Any]:
        """What a trained model says about one case, such as ``ask_model("loan_fails", amount_usd=50_000)``. What you
        leave out is averaged over real rows; ``effects`` tells how much each thing you gave changed the answer."""
        body = {"case": case} | ({"version": version} if version is not None else {})
        return self._request("POST", f"/ml/models/{model_name}/ask", json=body)

    # --- pipelines ---
    def pipelines(self) -> list[dict[str, Any]]:
        return self._request("GET", "/pipelines")

    def run_pipeline(
        self,
        name: str,
        params: dict[str, Any] | None = None,
        wait: bool = False,
        poll_s: float = 2.0,
        timeout_s: float = 3600,
    ) -> dict[str, Any]:
        run = self._request("POST", f"/pipelines/{name}/runs", json={"params": params or {}})
        if not wait:
            return run
        deadline = time.monotonic() + timeout_s
        while run["status"] in ("queued", "running"):
            if time.monotonic() > deadline:
                raise TimeoutError(f"run {run['id']} still {run['status']}")
            time.sleep(poll_s)
            run = self._request("GET", f"/pipelines/runs/{run['id']}")
        return run

    def run_logs(self, run_id: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/pipelines/runs/{run_id}/logs")

    def export_project(self, project: str, folder: str | Path, prune: bool = False) -> dict[str, list[str]]:
        """Write a project's SQL models, dashboards and notebooks to ``folder`` as text files, for example in Git.
        Files there that the project no longer has are returned as ``left_over``, and deleted with ``prune``."""
        files = self._request("GET", f"/projects/{_seg(project)}/files")["files"]
        root = Path(folder)
        for path in files:  # a server must not write elsewhere, nor for example to .git
            if not _PROJECT_PATH.fullmatch(path):
                raise ValueError(f"refusing to write {path!r}: not a file of a project that this version knows")
        old = read_project_folder(root) if (root / PROJECT_FILE).exists() else {}
        for path, body in files.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            if old.get(path) != body:
                target.write_text(body, encoding="utf-8", newline="\n")
        left = sorted(set(old) - set(files))
        for path in left if prune else []:
            (root / path).unlink()
        return {"written": sorted(p for p in files if old.get(p) != files[p]), "left_over": left}

    def import_project(self, project: str, folder: str | Path, apply: bool = False) -> dict[str, Any]:
        """What importing ``folder`` would change in the project; with ``apply`` (engineer+) also change it. Nothing is
        deleted, tables are not built, and what is replaced can be restored in the workspace."""
        files, url = read_project_folder(Path(folder)), f"/projects/{_seg(project)}/files"
        plan = self._request("POST", url, json={"files": files})
        if not apply:
            return plan
        body = {"files": files, "dry_run": False, "expected_state": plan["state"]}
        return self._request("POST", url, json=body)

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
