import os

# Unit tests never touch real services; provide the settings the control-plane modules require.
os.environ.setdefault("OLH_JWT_SECRET", "unit-test-secret-unit-test-secret-0123456789")
os.environ.setdefault("OLH_POLARIS_ROOT_ID", "x")
os.environ.setdefault("OLH_POLARIS_ROOT_SECRET", "x")
os.environ.setdefault("OLH_S3_ROOT_USER", "x")
os.environ.setdefault("OLH_S3_ROOT_PASSWORD", "x")
os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")

from typing import Any  # noqa: E402

import pytest  # noqa: E402
from ml_testutil import FakeContext, synthetic_features  # noqa: E402


@pytest.fixture
def catalog(tmp_path):
    from pyiceberg.catalog.sql import SqlCatalog

    return SqlCatalog("test", uri=f"sqlite:///{tmp_path}/catalog.db", warehouse=f"file://{tmp_path}/warehouse")


@pytest.fixture
def feature_table(catalog):
    import pyarrow as pa

    df = synthetic_features()
    arrow = pa.Table.from_pandas(df, preserve_index=False).cast(
        pa.schema(
            [
                ("symbol", pa.string()),
                ("trade_date", pa.date32()),
                ("close", pa.float64()),
                ("ret_1d", pa.float64()),
                ("vol_20d", pa.float64()),
                ("target_ret_fwd_5d", pa.float64()),
            ]
        )
    )
    catalog.create_namespace("gld_test")
    tbl = catalog.create_table("gld_test.features", schema=arrow.schema)
    tbl.append(arrow)
    return "gld_test.features"


@pytest.fixture
def mlflow_uri(tmp_path, monkeypatch):
    """A local MLflow tracking store (SQLite + local artifacts) used by the pipelines under test."""
    import openlakehouse_ml.pipelines as pl

    monkeypatch.chdir(tmp_path)  # default artifact root ./mlruns lands in tmp
    uri = f"sqlite:///{tmp_path}/mlflow.db"
    monkeypatch.setattr(pl, "_tracking_uri", lambda: uri)
    return uri


@pytest.fixture
def make_ctx(catalog):
    def _make(params: dict[str, Any], pipeline: str = "train_tabular", run_id: str = "r1") -> FakeContext:
        return FakeContext(catalog, params, pipeline=pipeline, run_id=run_id)

    return _make
