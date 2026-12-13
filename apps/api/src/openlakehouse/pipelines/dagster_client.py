"""Minimal Dagster GraphQL client used by the control plane in the full profile (ADR-0017).

Only plain HTTP: the API process does not import Dagster. Jobs are named after pipelines
(:func:`job_name`) and live in the code location ``OLH_DAGSTER_LOCATION``
(``packages/orchestration-dagster``).
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from ..config import get_settings

# Dagster run statuses (DagsterRunStatus).
TERMINAL = {"SUCCESS", "FAILURE", "CANCELED"}
CLAIM_OP = "olh_claim"
REPOSITORY = "__repository__"  # repository name Dagster gives a code location's `Definitions`


class DagsterError(RuntimeError):
    """Dagster rejected a request or could not be reached."""


def job_name(pipeline: str) -> str:
    """Dagster job name for a pipeline plugin (Dagster names allow ``[A-Za-z0-9_]``)."""
    return re.sub(r"[^A-Za-z0-9_]", "_", pipeline)


def run_config(run_id: str) -> dict[str, Any]:
    """Run config carrying the control-plane run id to the claim op."""
    return {"ops": {CLAIM_OP: {"config": {"run_id": run_id}}}}


_LAUNCH = """
mutation Launch($executionParams: ExecutionParams!) {
  launchRun(executionParams: $executionParams) {
    __typename
    ... on LaunchRunSuccess { run { runId status } }
    ... on RunConfigValidationInvalid { errors { message } }
    ... on Error { message }
  }
}"""

_RUNS = """
query Runs($ids: [String!]) {
  runsOrError(filter: {runIds: $ids}) {
    __typename
    ... on Runs { results { runId status jobName } }
    ... on Error { message }
  }
}"""

_TERMINATE = """
mutation Terminate($runId: String!) {
  terminateRun(runId: $runId) {
    __typename
    ... on Error { message }
  }
}"""

_VERSION = "query { version }"


class DagsterClient:
    def __init__(self, url: str | None = None, timeout: float | None = None, location: str | None = None) -> None:
        s = get_settings()
        self.url = (url or s.dagster_url or "").rstrip("/")
        self.timeout = timeout if timeout is not None else s.dagster_timeout_s
        self.location = location or s.dagster_location
        if not self.url:
            raise DagsterError("OLH_DAGSTER_URL is not set")

    def _gql(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            r = httpx.post(
                f"{self.url}/graphql", json={"query": query, "variables": variables or {}}, timeout=self.timeout
            )
        except httpx.HTTPError as e:
            raise DagsterError(f"Dagster unreachable: {type(e).__name__}: {e}") from e
        if r.status_code != 200:
            raise DagsterError(f"Dagster GraphQL HTTP {r.status_code}: {r.text[:300]}")
        body = r.json()
        if body.get("errors"):
            raise DagsterError(f"Dagster GraphQL error: {body['errors'][0].get('message', body['errors'])}"[:500])
        return body["data"]

    def version(self) -> str:
        return str(self._gql(_VERSION)["version"])

    def launch(self, pipeline: str, olh_run_id: str, tags: dict[str, str] | None = None) -> str:
        params = {
            "selector": {
                "repositoryLocationName": self.location,
                "repositoryName": REPOSITORY,
                "jobName": job_name(pipeline),
            },
            "runConfigData": run_config(olh_run_id),
            "executionMetadata": {"tags": [{"key": k, "value": v} for k, v in (tags or {}).items()]},
        }
        res = self._gql(_LAUNCH, {"executionParams": params})["launchRun"]
        if res["__typename"] == "LaunchRunSuccess":
            return res["run"]["runId"]
        msg = res.get("message") or "; ".join(e["message"] for e in res.get("errors", []))
        raise DagsterError(f"launchRun failed ({res['__typename']}): {msg}"[:1000])

    def statuses(self, run_ids: list[str]) -> dict[str, str]:
        """Status per Dagster run id; ids Dagster does not know are absent."""
        if not run_ids:
            return {}
        res = self._gql(_RUNS, {"ids": run_ids})["runsOrError"]
        if res["__typename"] != "Runs":
            raise DagsterError(f"runsOrError: {res.get('message')}")
        return {r["runId"]: r["status"] for r in res["results"]}

    def terminate(self, run_id: str) -> bool:
        res = self._gql(_TERMINATE, {"runId": run_id})["terminateRun"]
        return res["__typename"] == "TerminateRunSuccess"


def external_url(run_id: str | None) -> str | None:
    s = get_settings()
    base = s.dagster_public_url or s.dagster_url
    if not run_id or not base:
        return None
    return f"{base.rstrip('/')}/runs/{run_id}"
