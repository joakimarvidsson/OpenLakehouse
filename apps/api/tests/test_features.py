"""Feature views API (ADR-0033): roles, checks against the source schema, audit, point-in-time lookup."""

from __future__ import annotations

import datetime as dt

import pyarrow as pa
import pytest
from fastapi.testclient import TestClient

VIEW = {
    "name": "px",
    "description": "daily prices",
    "source_table": "slv_t.prices",
    "entity_column": "ticker",
    "time_column": "day",
    "features": ["close", "volume"],
    "availability_lag_s": 86400,
}


@pytest.fixture
def env(control_db, monkeypatch, tmp_path):
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.routers import features as routes
    from openlakehouse.security import hash_password, issue_token
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/iceberg.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("slv_t")
    schema = pa.schema(
        [
            ("ticker", pa.string()),
            ("day", pa.date32()),
            ("close", pa.float64()),
            ("volume", pa.int64()),
            ("name", pa.string()),
            ("target_next", pa.float64()),
        ]
    )
    tbl = cat.create_table("slv_t.prices", schema=schema)
    d = dt.date.fromisoformat
    tbl.append(
        pa.table(
            {
                "ticker": ["A", "A", "A", "B"],
                "day": [d("2024-01-01"), d("2024-01-02"), d("2024-01-03"), d("2024-01-01")],
                "close": [10.0, 11.0, 12.0, 20.0],
                "volume": [100, 110, 120, 200],
                "name": ["a", "a", "a", "b"],
                "target_next": [1.0, 2.0, 3.0, 4.0],
            },
            schema=schema,
        )
    )
    seen = []
    from openlakehouse.lakehouse.catalog import access_for

    monkeypatch.setattr(
        routes, "principal_catalog", lambda p, environment="prod", access=None: seen.append(access_for(p)) or cat
    )
    sessions = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            sessions[role] = issue_token(u)[0]
        db.commit()
    client = TestClient(create_app(run_startup=False))

    def call(role, method, path, **kw):
        return client.request(
            method, f"/api/features{path}", headers={"Authorization": f"Bearer {sessions[role]}"}, **kw
        )

    return {"call": call, "catalog": cat, "seen": seen}


def audit_actions():
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(e.action, e.username, e.resource) for e in db.query(AuditEvent).order_by(AuditEvent.id)]


def test_crud_roles_and_audit(env):
    call = env["call"]
    assert call("analyst", "POST", "/views", json=VIEW).status_code == 403
    r = call("engineer", "POST", "/views", json=VIEW)
    assert r.status_code == 201, r.text
    assert r.json()["features"] == ["close", "volume"] and r.json()["created_by"] == "engineer"
    assert env["seen"] == ["write"]  # the source schema was read with the caller's own catalog access
    assert call("engineer", "POST", "/views", json=VIEW).status_code == 409
    assert [v["name"] for v in call("viewer", "GET", "/views").json()] == ["px"]
    assert call("viewer", "GET", "/views/px").json()["availability_lag_s"] == 86400
    assert call("viewer", "PATCH", "/views/px", json={"features": ["close"]}).status_code == 403
    r = call("engineer", "PATCH", "/views/px", json={"features": ["close"], "ttl_s": 3600, "description": "x"})
    assert r.status_code == 200 and r.json()["features"] == ["close"] and r.json()["ttl_s"] == 3600
    r = call("engineer", "PATCH", "/views/px", json={"clear_ttl": True})
    assert r.json()["ttl_s"] is None and r.json()["updated_by"] == "engineer"
    assert call("analyst", "DELETE", "/views/px").status_code == 403
    assert call("engineer", "DELETE", "/views/px").status_code == 204
    assert call("viewer", "GET", "/views/px").status_code == 404
    acts = [a for a in audit_actions() if a[0].startswith("features.")]
    assert [a[0] for a in acts] == [
        "features.view.create",
        "features.view.update",
        "features.view.update",
        "features.view.delete",
    ]
    assert all(a[1] == "engineer" and a[2] == "px" for a in acts)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"source_table": "slv_t.missing"}, "not found"),
        ({"features": ["target_next"]}, "label-like"),
        ({"features": ["name"]}, "numeric"),
        ({"features": ["nope"]}, "has no columns"),
        ({"time_column": "close", "features": ["volume"]}, "date or timestamp"),
        ({"name": "Has Space"}, "name must match"),
        ({"availability_lag_s": -5}, "greater than or equal"),
    ],
)
def test_definitions_are_checked_against_the_table(env, change, error):
    r = env["call"]("engineer", "POST", "/views", json={**VIEW, **change})
    assert r.status_code == 422 and error in r.text, r.text


def test_patch_is_checked_too(env):
    call = env["call"]
    call("engineer", "POST", "/views", json=VIEW)
    r = call("engineer", "PATCH", "/views/px", json={"features": ["target_next"]})
    assert r.status_code == 422
    assert call("viewer", "GET", "/views/px").json()["features"] == ["close", "volume"]


def test_point_in_time_lookup(env):
    call = env["call"]
    call("engineer", "POST", "/views", json=VIEW)
    assert call("viewer", "GET", "/views/px/values", params={"entity": "A"}).status_code == 403
    # Day D is usable from D+1 00:00: at 2024-01-03 00:00 the 01-02 row has just become available.
    r = call("analyst", "GET", "/views/px/values", params={"entity": "A", "as_of": "2024-01-03T00:00:00Z"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["found"] and body["values"] == {"close": 11.0, "volume": 110} and body["event_time"] == "2024-01-02"
    r = call("analyst", "GET", "/views/px/values", params={"entity": "A", "as_of": "2024-01-02T23:59:59Z"})
    assert r.json()["values"]["close"] == 10.0
    assert env["seen"][-1] == "read"
    r = call("analyst", "GET", "/views/px/values", params={"entity": "A", "as_of": "2024-01-01T12:00:00Z"})
    assert r.json() | {"as_of": None} == {
        "view": "px",
        "entity": "A",
        "snapshot_id": r.json()["snapshot_id"],
        "found": False,
        "as_of": None,
        "values": None,
        "event_time": None,
    }
    assert call("analyst", "GET", "/views/px/values", params={"entity": "Z"}).json()["found"] is False
    call("engineer", "PATCH", "/views/px", json={"ttl_s": 86400})
    r = call("analyst", "GET", "/views/px/values", params={"entity": "A", "as_of": "2024-02-01T00:00:00Z"})
    assert r.json()["found"] is False  # older than the TTL
    assert ("features.view.lookup", "analyst", "px") in audit_actions()


def test_online_values_need_the_right_to_read_the_table(env, monkeypatch):  # ADR-0258
    from openlakehouse import online_features as online
    from openlakehouse.db import FeatureView, session_scope
    from openlakehouse.routers import features as routes
    from pyiceberg.exceptions import NoSuchTableError

    call = env["call"]
    call("engineer", "POST", "/views", json=VIEW)
    ask = {"views": ["px"], "entities": ["A", "Z", "A"]}
    r = call("analyst", "POST", "/online", json=ask)
    assert r.status_code == 409 and "publish_features" in r.text
    assert call("viewer", "GET", "/views/px").json()["online"] is None

    def publish():
        with session_scope() as db:
            view = db.query(FeatureView).one()
            at = dt.datetime(2024, 1, 3, tzinfo=dt.UTC)
            online.publish(db, view, {"A": (at, {"close": 12.0, "volume": 120})}, 2**60)
            db.commit()

    publish()
    assert call("viewer", "GET", "/views/px").json()["online"]["entities"] == 1
    assert call("viewer", "POST", "/online", json=ask).status_code == 403
    seen = len(env["seen"])
    r = call("analyst", "POST", "/online", json=ask)
    assert r.status_code == 200, r.text
    first, second = r.json()["rows"]
    assert first["values"] == {"px__close": 12.0, "px__volume": 120} and first["missing"] == []
    assert second == {"entity": "Z", "values": dict.fromkeys(first["values"]), "event_times": {}, "missing": ["px"]}
    assert env["seen"][seen:] == ["read"], "the catalog was asked as the caller"
    assert ("features.online.read", "analyst", "px") in audit_actions()

    class Closed:
        def load_table(self, table):
            raise NoSuchTableError(table)

    with monkeypatch.context() as m:
        m.setattr(routes, "principal_catalog", lambda p, **kw: Closed())
        r = call("analyst", "POST", "/online", json=ask)
        assert r.status_code == 422 and "12.0" not in r.text

    # Another definition: the old values would have the wrong names. A new description changes nothing.
    call("engineer", "PATCH", "/views/px", json={"description": "daily"})
    assert call("analyst", "POST", "/online", json=ask).status_code == 200
    call("engineer", "PATCH", "/views/px", json={"features": ["close"]})
    assert call("analyst", "POST", "/online", json=ask).status_code == 409
    publish()
    assert call("analyst", "DELETE", "/views/px/online").status_code == 403
    assert call("engineer", "DELETE", "/views/px/online").status_code == 204
    assert call("viewer", "GET", "/views/px").json()["online"] is None
    publish()
    assert call("engineer", "DELETE", "/views/px").status_code == 204
    with session_scope() as db:
        assert db.query(online.OnlineFeature).count() == 0


def test_training_sets_lists_only_built_sets(env):
    import json

    cat = env["catalog"]
    assert env["call"]("viewer", "GET", "/training-sets").json() == []
    cat.create_namespace("gld_ml")
    schema = pa.schema([("symbol", pa.string()), ("target_y", pa.float64())])
    t = cat.create_table("gld_ml.training_demo", schema=schema)
    t.append(pa.table({"symbol": ["A", "B"], "target_y": [1.0, 2.0]}, schema=schema))
    with t.transaction() as tx:
        tx.set_properties(**{"olh.training.definition": json.dumps({"labels": ["target_y"], "views": []})})
    cat.create_table("gld_ml.predictions_m", schema=schema)
    cat.create_table("gld_ml.training_unmarked", schema=schema)
    out = env["call"]("viewer", "GET", "/training-sets").json()
    assert [(o["name"], o["table"], o["rows"]) for o in out] == [("demo", "gld_ml.training_demo", 2)]
    assert out[0]["definition"]["labels"] == ["target_y"]


def test_a_lookup_opens_only_the_files_with_the_entity(tmp_path):
    """The filter may skip files, never change an answer: it finds what comparing the texts finds."""
    from openlakehouse.routers.features import only_entity
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/iceberg.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("s")
    types = {"txt": pa.string(), "small": pa.int32(), "big": pa.int64(), "num": pa.float64(), "flag": pa.bool_()}
    parts = [
        {"txt": ["1", "a'b"], "small": [1, -5], "big": [1, 2], "num": [1.0, 2.5], "flag": [True, True]},
        {"txt": ["007", None], "small": [7, None], "big": [10**12, None], "num": [7.0, None], "flag": [False, None]},
    ]
    tbl = cat.create_table("s.t", schema=pa.schema(list(types.items())))
    for part in parts:
        tbl.append(pa.table(part, schema=pa.schema(list(types.items()))))
    asked = [
        "1",
        "a'b",
        "007",
        "7",
        "-5",
        "-0",
        "0",
        " 7",
        "1.0",
        "2.5",
        str(10**12),
        "9" * 30,
        "3000000000",
        "True",
        "nope",
    ]
    for column in types:
        whole = tbl.scan(selected_fields=(column,)).to_arrow()[column].to_pylist()
        for entity in asked:
            some = tbl.scan(row_filter=only_entity(tbl, column, entity), selected_fields=(column,)).to_arrow()
            found = [x for x in some[column].to_pylist() if x is not None and str(x) == entity]
            assert found == [x for x in whole if x is not None and str(x) == entity], (column, entity)
    files = lambda c, e: len(list(tbl.scan(row_filter=only_entity(tbl, c, e)).plan_files()))  # noqa: E731
    assert files("txt", "a'b") == files("small", "7") == files("big", str(10**12)) == 1
    assert files("big", "007") == 2 and files("num", "7.0") == 2  # not handled: everything is read
