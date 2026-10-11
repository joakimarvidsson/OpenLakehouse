import importlib.util
import os
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

# Unit tests never touch real services; provide the settings the control-plane modules require.
os.environ.setdefault("OLH_JWT_SECRET", "unit-test-secret-unit-test-secret-0123456789")
os.environ.setdefault("OLH_POLARIS_ROOT_ID", "x")
os.environ.setdefault("OLH_POLARIS_ROOT_SECRET", "x")
os.environ.setdefault("OLH_S3_ROOT_USER", "x")
os.environ.setdefault("OLH_S3_ROOT_PASSWORD", "x")

import pytest  # noqa: E402
from pyiceberg.catalog.sql import SqlCatalog  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[3] / "infra" / "compose" / "fixtures" / "synthetic_api.py"


class FakeContext:
    """In-memory StepContext backed by a local SQLite/filesystem Iceberg catalog."""

    def __init__(self, catalog: Any, params: dict[str, Any], pipeline: str = "ingest_test", run_id: str = "r1") -> None:
        self.catalog, self.params, self.pipeline, self.run_id = catalog, params, pipeline, run_id
        self.logs: list[tuple[str, str]] = []
        self.checks: list[dict[str, Any]] = []
        self.edges: list[tuple[list[str], list[str]]] = []

    def sql(self, query: str):  # pragma: no cover — connectors do not use the SQL engine
        raise NotImplementedError

    def log(self, message: str, level: str = "INFO") -> None:
        self.logs.append((level, message))

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False) -> bool:
        self.checks.append({"table": table, "check": check, "passed": passed, "observed": observed, "warn": warn_only})
        return passed

    def lineage(self, sources: list[str], targets: list[str]) -> None:
        self.edges.append((sources, targets))


@pytest.fixture
def catalog(tmp_path):
    return SqlCatalog("test", uri=f"sqlite:///{tmp_path}/catalog.db", warehouse=f"file://{tmp_path}/warehouse")


@pytest.fixture
def make_ctx(catalog):
    def _make(params: dict[str, Any], run_id: str = "r1") -> FakeContext:
        return FakeContext(catalog, params, run_id=run_id)

    return _make


@pytest.fixture(scope="session")
def synthetic_api():
    """The e2e synthetic JSON API fixture, served in-process on an ephemeral port."""
    spec = importlib.util.spec_from_file_location("synthetic_api", FIXTURE)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), mod.Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
