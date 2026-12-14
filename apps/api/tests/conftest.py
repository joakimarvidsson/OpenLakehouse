import os

# Unit tests never touch real services; provide the required settings.
os.environ.setdefault("OLH_JWT_SECRET", "unit-test-secret-unit-test-secret-0123456789")
os.environ.setdefault("OLH_POLARIS_ROOT_ID", "x")
os.environ.setdefault("OLH_POLARIS_ROOT_SECRET", "x")
os.environ.setdefault("OLH_S3_ROOT_USER", "x")
os.environ.setdefault("OLH_S3_ROOT_PASSWORD", "x")
# Per-user Polaris principals (ADR-0035) are exercised by test_principals.py with a fake Polaris.
os.environ.setdefault("OLH_CATALOG_USER_PRINCIPALS", "false")

import pytest  # noqa: E402


@pytest.fixture
def control_db(tmp_path, monkeypatch):
    """A throw-away SQLite control-plane database (schema from the ORM models).

    The lakehouse catalog is replaced by a placeholder: step-loop tests use stub pipelines that do
    not touch Iceberg."""
    from sqlalchemy import BigInteger
    from sqlalchemy.ext.compiler import compiles

    @compiles(BigInteger, "sqlite")
    def _bigint_sqlite(type_, compiler, **kw):  # SQLite only auto-increments INTEGER PRIMARY KEY
        return "INTEGER"

    from openlakehouse import db
    from openlakehouse.config import get_settings
    from openlakehouse.lakehouse import catalog

    monkeypatch.setenv("OLH_DATABASE_URL", f"sqlite:///{tmp_path / 'control.db'}")
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()
    db.Base.metadata.create_all(db.get_engine())
    monkeypatch.setattr(catalog, "get_catalog", lambda access, environment="prod": f"catalog:{access}")
    yield db
    db.get_engine().dispose()
    db.get_engine.cache_clear()
    db._session_factory.cache_clear()
    get_settings.cache_clear()
