from __future__ import annotations

import io
import os
import time
import uuid
from dataclasses import dataclass
from typing import Any

import httpx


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
    ``/api``) or directly at the API service. Credentials default to OLH_USER / OLH_PASSWORD."""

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
        if token is None:
            username = username or os.environ.get("OLH_USER")
            password = password or os.environ.get("OLH_PASSWORD")
            if not (username and password):
                raise ValueError("provide token or username/password (or OLH_USER/OLH_PASSWORD)")
            token = self._request("POST", "/auth/login", json={"username": username, "password": password}, auth=False)[
                "access_token"
            ]
        self._http.headers["Authorization"] = f"Bearer {token}"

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

    # --- catalog ---
    def namespaces(self) -> list[dict[str, Any]]:
        return self._request("GET", "/catalog/namespaces")

    def tables(self, namespace: str) -> list[dict[str, Any]]:
        return self._request("GET", f"/catalog/namespaces/{namespace}/tables")

    def table(self, namespace: str, name: str) -> dict[str, Any]:
        return self._request("GET", f"/catalog/tables/{namespace}/{name}")

    # --- sql ---
    def sql(self, query: str, limit: int = 1000) -> QueryResult:
        body = self._request("POST", "/sql/execute", json={"sql": query, "limit": limit, "query_id": uuid.uuid4().hex})
        return QueryResult(
            body["query_id"], body["columns"], body["rows"], body["row_count"], body["truncated"], body["elapsed_ms"]
        )

    def sql_arrow(self, query: str):
        """Full result as a pyarrow.Table (via Parquet export; no row cap besides the server's export limit)."""
        import pyarrow.parquet as pq

        r = self._request("POST", "/sql/export", json={"sql": query, "format": "parquet"}, raw=True)
        return pq.read_table(io.BytesIO(r.content))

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

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> Client:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
