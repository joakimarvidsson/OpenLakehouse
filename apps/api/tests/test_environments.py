"""Catalog environments (ADR-0034): config, scoped names, per-environment catalog routes and promotion."""

from __future__ import annotations

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

# ------------------------------------------------------------------ settings


def _settings(**kw):
    from openlakehouse.config import Settings

    return Settings(**kw)


def test_default_environments_and_catalog_names():
    s = _settings(catalog="lakehouse")
    assert s.environments == ["prod", "dev", "test"]
    assert s.catalog_for("prod") == "lakehouse"
    assert s.catalog_for("dev") == "lakehouse_dev"
    assert s.warehouse_location_for("test").endswith("/warehouse/lakehouse_test")
    with pytest.raises(ValueError, match="unknown environment"):
        s.catalog_for("staging")


def test_environments_are_configurable_and_validated():
    assert _settings(catalog_environments="").environments == ["prod"]
    assert _settings(catalog_environments="staging, dev,dev").environments == ["prod", "staging", "dev"]
    for bad in ("prod", "Dev", "1x", "dev-1", "a" * 17):
        with pytest.raises(ValueError, match="invalid catalog environment"):
            _ = _settings(catalog_environments=bad).environments


def test_scoped_ident_only_prefixes_tables_outside_prod():
    from openlakehouse.config import scoped_ident
    from openlakehouse.pipelines.scheduler import env_key

    assert scoped_ident("prod", "slv_x.t") == "slv_x.t"
    assert scoped_ident("dev", "slv_x.t") == "dev:slv_x.t"
    assert scoped_ident("dev", "models:/m/1") == "models:/m/1"
    assert scoped_ident("dev", "https://example.org/a.csv") == "https://example.org/a.csv"
    assert env_key("dev", "slv_x.t") == "dev:slv_x.t"
    assert env_key(None, "slv_x.t") == "slv_x.t"


def test_sql_environment_check():
    from fastapi import HTTPException
    from openlakehouse.routers.sql import _environment

    assert _environment("dev") == "dev"
    with pytest.raises(HTTPException) as e:
        _environment("staging")
    assert e.value.status_code == 422
    with pytest.raises(HTTPException) as e:
        _environment("dev", "trino")
    assert e.value.status_code == 400
    assert _environment("prod", "trino") == "prod"


def test_submit_rejects_unknown_environment(control_db):
    from openlakehouse.pipelines.base import Pipeline
    from openlakehouse.pipelines.runner import PipelineRunner

    r = PipelineRunner.__new__(PipelineRunner)
    r.pipelines = {"p": Pipeline(name="p", title="p", domain="t", description="", steps=[])}
    with pytest.raises(ValueError, match="unknown environment"):
        r.submit("p", {}, "u", environment="staging", db=object())


# ------------------------------------------------------------------ catalog routes + promotion


@pytest.fixture
def env(control_db, monkeypatch, tmp_path):
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.routers import catalog as routes
    from openlakehouse.security import hash_password, issue_token
    from pyiceberg.catalog.sql import SqlCatalog

    cats = {
        e: SqlCatalog(e, uri=f"sqlite:///{tmp_path}/iceberg_{e}.db", warehouse=f"file://{tmp_path}/wh_{e}")
        for e in ("prod", "dev", "test")
    }
    cats["dev"].create_namespace("slv_t")
    tbl = cats["dev"].create_table("slv_t.prices", schema=pa.schema([("ticker", pa.string()), ("close", pa.float64())]))
    tbl.append(pa.table({"ticker": ["A", "B"], "close": [1.0, 2.0]}))
    calls = []
    from openlakehouse.lakehouse.catalog import access_for

    def fake_catalog(p, environment="prod", access=None):
        calls.append((access or access_for(p), environment))
        return cats[environment]

    monkeypatch.setattr(routes, "principal_catalog", fake_catalog)
    sessions = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer", "admin"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            sessions[role] = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))

    def call(role, method, path, **kw):
        return client.request(
            method, f"/api/catalog{path}", headers={"Authorization": f"Bearer {sessions[role]}"}, **kw
        )

    return {"call": call, "cats": cats, "calls": calls}


def _audit():
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(e.action, e.outcome, e.username, e.resource) for e in db.query(AuditEvent).order_by(AuditEvent.id)]


def test_environments_listing(env):
    r = env["call"]("viewer", "GET", "/environments")
    assert r.status_code == 200
    body = r.json()
    assert [e["name"] for e in body] == ["prod", "dev", "test"]
    assert body[0]["default"] and body[0]["promote_requires"] == "admin"
    assert body[1]["catalog"].endswith("_dev") and body[1]["promote_requires"] == "engineer"


def test_browsing_is_per_environment(env):
    call = env["call"]
    assert [n["name"] for n in call("viewer", "GET", "/namespaces", params={"environment": "dev"}).json()] == ["slv_t"]
    assert call("viewer", "GET", "/namespaces").json() == []
    assert call("viewer", "GET", "/tables/slv_t/prices").status_code == 404
    r = call("viewer", "GET", "/tables/slv_t/prices", params={"environment": "dev"})
    assert r.status_code == 200 and r.json()["environment"] == "dev"
    assert call("viewer", "GET", "/namespaces", params={"environment": "staging"}).status_code == 422
    assert ("read", "dev") in env["calls"]

    r = call("engineer", "POST", "/namespaces", params={"environment": "test"}, json={"name": "sbx_tmp"})
    assert r.status_code == 201
    assert ("sbx_tmp",) in env["cats"]["test"].list_namespaces()
    assert ("sbx_tmp",) not in env["cats"]["prod"].list_namespaces()
    assert ("catalog.namespace.create", "allowed", "engineer", "test:sbx_tmp") in _audit()


def test_promotion_roles(env):
    call = env["call"]
    body = {"namespace": "slv_t", "table": "prices", "from_environment": "dev", "to_environment": "prod"}
    assert call("analyst", "POST", "/promote", json=body).status_code == 403
    r = call("engineer", "POST", "/promote", json=body)
    assert r.status_code == 403 and "admin" in r.json()["detail"]
    assert ("catalog.promote", "denied", "engineer", "prod:slv_t.prices") in _audit()
    assert call("engineer", "POST", "/promote", json={**body, "to_environment": "dev"}).status_code == 422
    assert call("engineer", "POST", "/promote", json={**body, "to_environment": "staging"}).status_code == 422
    assert (
        call("engineer", "POST", "/promote", json={**body, "table": "nope", "to_environment": "test"}).status_code
        == 404
    )
    assert call("engineer", "POST", "/promote", json={**body, "to_environment": "test"}).status_code == 200


def test_promotion_copies_snapshot_then_replaces_and_widens(env):
    from openlakehouse.db import LineageEdge, session_scope

    call, cats = env["call"], env["cats"]
    body = {"namespace": "slv_t", "table": "prices", "from_environment": "dev"}
    r = call("admin", "POST", "/promote", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["created"] and out["rows"] == 2 and out["to_environment"] == "prod"
    prod = cats["prod"].load_table("slv_t.prices")
    assert sorted(prod.scan().to_arrow()["ticker"].to_pylist()) == ["A", "B"]
    src_snap = cats["dev"].load_table("slv_t.prices").current_snapshot().snapshot_id
    assert prod.properties["olh.promoted_from"] == f"dev:slv_t.prices@{src_snap}"
    assert prod.properties["olh.promoted_by"] == "admin"

    # dev evolves: new column, different rows; a second promotion replaces prod atomically
    dev = cats["dev"].load_table("slv_t.prices")
    with dev.update_schema() as us:
        us.add_column("volume", __import__("pyiceberg.types", fromlist=["LongType"]).LongType())
    dev = dev.refresh()
    dev.overwrite(pa.table({"ticker": ["C"], "close": [3.0], "volume": [7]}))
    r = call("admin", "POST", "/promote", json=body)
    assert r.status_code == 200 and not r.json()["created"] and r.json()["rows"] == 1
    prod = prod.refresh()
    assert prod.scan().to_arrow().to_pylist() == [{"ticker": "C", "close": 3.0, "volume": 7}]
    assert len(list(prod.snapshots())) >= 2  # history kept: the old prod contents stay time-travelable

    with session_scope() as db:
        edges = {(e.source, e.target, e.pipeline) for e in db.query(LineageEdge)}
    assert ("dev:slv_t.prices", "slv_t.prices", "catalog.promote") in edges
    assert any(a[0] == "catalog.promote" and a[1] == "allowed" for a in _audit())


def test_promotion_of_empty_table_is_refused(env):
    env["cats"]["dev"].create_table("slv_t.empty", schema=pa.schema([("x", pa.int64())]))
    body = {"namespace": "slv_t", "table": "empty", "from_environment": "dev", "to_environment": "test"}
    assert env["call"]("engineer", "POST", "/promote", json=body).status_code == 409


def test_lineage_graph_keeps_layers_for_env_tables():
    from openlakehouse.db import LineageEdge
    from openlakehouse.routers.lineage import build_graph

    g = build_graph([LineageEdge(source="dev:brz_x.a", target="dev:slv_x.b", pipeline="p", step="s", run_id="r")])
    assert {n.id: n.layer for n in g.nodes} == {"dev:brz_x.a": "bronze", "dev:slv_x.b": "silver"}
