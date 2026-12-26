"""The migrations give the tables the models describe, and the newest ones can be taken back."""

from __future__ import annotations

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from openlakehouse import db, migrate
from sqlalchemy import create_engine, inspect, text


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    from openlakehouse.config import get_settings

    url = f"sqlite:///{tmp_path}/fresh.db"
    monkeypatch.setenv("OLH_DATABASE_URL", url)
    get_settings.cache_clear()
    cfg = migrate.alembic_config()
    engine = create_engine(url)
    yield cfg, engine
    engine.dispose()
    get_settings.cache_clear()


def test_migrations_match_the_models_and_metrics_can_be_taken_back(fresh):
    cfg, engine = fresh
    assert len(ScriptDirectory.from_config(cfg).get_heads()) == 1
    command.upgrade(cfg, "head")
    with engine.connect() as c:
        diff = compare_metadata(MigrationContext.configure(c), db.Base.metadata)
    changed = [
        d for d in diff if isinstance(d, tuple) and d[0] in ("add_table", "remove_table", "add_column", "remove_column")
    ]
    assert changed == []

    # A widget that shows a metric has no SQL, so it goes with the metrics (ADR-0096). The others stay.
    now = "2026-12-26 00:00:00"
    with engine.begin() as c:
        for i, metric in (("a", '{"name": "m"}'), ("b", None)):
            c.execute(
                text(
                    "INSERT INTO dashboard_widgets (id, dashboard_id, title, metric, engine, chart, position,"
                    " position_index, created_at, updated_at)"
                    " VALUES (:i, 'd', 't', :m, 'duckdb', '{}', '{}', 0, :n, :n)"
                ),
                {"i": i, "m": metric, "n": now},
            )
    command.downgrade(cfg, "e4a6c8d0f2b5")
    with engine.connect() as c:
        assert c.execute(text("SELECT id FROM dashboard_widgets")).scalars().all() == ["b"]
    left = set(inspect(engine).get_table_names())
    assert "dashboards" in left and not {"metric_defs", "metric_alerts"} & left
    command.upgrade(cfg, "head")
