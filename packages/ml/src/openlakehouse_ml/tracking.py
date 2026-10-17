"""MLflow plumbing: tracking URI, Iceberg dataset sources, code version."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from mlflow.data.dataset_source import DatasetSource

PACKAGE_DIR = Path(__file__).resolve().parent


class IcebergDatasetSource(DatasetSource):
    """An Iceberg table at a snapshot, as recorded in MLflow dataset inputs (``source_type = "iceberg"``).

    ``uri`` (``iceberg://<catalog>/<namespace>.<table>@<snapshot_id>``) is enough to re-read exactly the same
    rows later with time travel (``FOR VERSION AS OF`` / ``scan(snapshot_id=...)``)."""

    def __init__(self, catalog: str, table: str, snapshot_id: int | str) -> None:
        self.catalog = catalog
        self.table = table
        self.snapshot_id = str(snapshot_id)

    @property
    def uri(self) -> str:
        return f"iceberg://{self.catalog}/{self.table}@{self.snapshot_id}"

    @staticmethod
    def _get_source_type() -> str:
        return "iceberg"

    def load(self) -> Any:
        raise NotImplementedError("read the table through the platform (SQL or pyiceberg) at snapshot_id")

    @staticmethod
    def _can_resolve(raw_source: Any) -> bool:
        return isinstance(raw_source, str) and raw_source.startswith("iceberg://")

    @classmethod
    def _resolve(cls, raw_source: Any) -> IcebergDatasetSource:
        rest = str(raw_source).removeprefix("iceberg://")
        catalog, _, tail = rest.partition("/")
        table, _, snap = tail.partition("@")
        return cls(catalog, table, snap)

    def to_dict(self) -> dict[str, Any]:
        return {"uri": self.uri, "catalog": self.catalog, "table": self.table, "snapshot_id": self.snapshot_id}

    @classmethod
    def from_dict(cls, source_dict: dict[Any, Any]) -> IcebergDatasetSource:
        return cls(source_dict["catalog"], source_dict["table"], source_dict["snapshot_id"])


def code_sha256() -> str:
    """Hash of this package's source files: identifies the training code even without a git checkout."""
    h = hashlib.sha256()
    for p in sorted(PACKAGE_DIR.rglob("*.py")):
        h.update(p.relative_to(PACKAGE_DIR).as_posix().encode())
        h.update(b"\0")
        h.update(p.read_bytes())
    return h.hexdigest()


def git_commit() -> str | None:
    """Commit the image was built from (``OLH_GIT_SHA``, set at build time), if known."""
    sha = os.environ.get("OLH_GIT_SHA", "").strip()
    return sha if sha and sha != "unknown" else None


def configure(tracking_uri: str | None) -> Any:
    """Point MLflow at the platform tracking server and return a client."""
    if not tracking_uri:
        raise RuntimeError(
            "MLflow is not configured in this deployment (OLH_MLFLOW_TRACKING_URI); start the mlflow service"
        )
    os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    import mlflow
    from mlflow import MlflowClient

    mlflow.set_tracking_uri(tracking_uri)
    mlflow.set_registry_uri(tracking_uri)
    return MlflowClient(tracking_uri=tracking_uri, registry_uri=tracking_uri)


def experiment_id(client: Any, name: str) -> str:
    exp = client.get_experiment_by_name(name)
    if exp is not None:
        if exp.lifecycle_stage == "deleted":
            client.restore_experiment(exp.experiment_id)
        return exp.experiment_id
    try:
        return client.create_experiment(name, tags={"olh.managed": "true"})
    except Exception:  # noqa: BLE001 — created concurrently by another run
        exp = client.get_experiment_by_name(name)
        if exp is None:
            raise
        return exp.experiment_id
