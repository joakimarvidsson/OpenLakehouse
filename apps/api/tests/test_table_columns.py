"""Change the columns of a table, see what that breaks, and go back (ADR-0094)."""

from __future__ import annotations

import pyarrow as pa
import pytest
from test_actions import connect, tool
from test_actions import env as apps  # noqa: F401 - the same catalog, with a connected app
from test_describe import env  # noqa: F401 - a catalog with gld_markets.daily_close

URL = "/catalog/tables/gld_markets/daily_close"
L = "lakehouse.gld_markets.daily_close"


@pytest.fixture
def call(env):  # noqa: F811
    def go(path="", role="engineer", method="POST", **body):
        kw = {} if method == "GET" else {"json": body}
        return env["call"](method, f"{URL}/columns{path}", role, **kw)

    return go


def _id(call):
    return call(method="GET", role="viewer").json()["schema_id"]


def _change(call, *changes, path="", **kw):
    return call(path, changes=list(changes), schema_id=_id(call), **kw)


def _rows(env, table="gld_markets.daily_close"):  # noqa: F811
    return env["cat"].load_table(table).scan().to_arrow().to_pylist()


def test_change_in_one_commit_and_go_back(env, call):  # noqa: F811
    r = _change(
        call,
        {"op": "drop", "name": "private_note"},
        {"op": "rename", "name": "close_usd", "to": "private_note"},  # takes the name of the dropped one
        {"op": "add", "name": "volume", "type": "decimal(18, 2)", "doc": "Shares."},
    )
    assert r.status_code == 200, r.text
    assert [(c["name"], c["type"]) for c in r.json()["schema"]] == [
        ("symbol", "string"),
        ("private_note", "double"),
        ("volume", "decimal(18, 2)"),
    ]
    assert len(r.json()["snapshots"]) == 1  # no data was written
    assert _rows(env) == [{"symbol": "AAA", "private_note": 10.5, "volume": None}]

    seen = call(method="GET", role="viewer").json()
    (before,) = seen["earlier"]
    assert before["blocked"] is None
    assert before["going_back"] == ["brings back private_note", "removes volume", "renames private_note to close_usd"]
    body = {"schema_id": seen["schema_id"], "to_schema_id": before["schema_id"]}
    assert call("/restore", role="analyst", **body).status_code == 403
    assert call("/restore", **body).status_code == 200
    assert _rows(env) == [{"symbol": "AAA", "close_usd": 10.5, "private_note": "do not send"}]
    assert call("/restore", **body).status_code == 409  # based on columns that are no longer current
    assert call("/restore", **{**body, "schema_id": before["schema_id"], "to_schema_id": 99}).status_code == 422


@pytest.mark.parametrize(
    ("changes", "why"),
    [
        ([{"op": "add", "name": "Volume", "type": "long"}], "Invalid column name"),
        ([{"op": "add", "name": "a.b", "type": "long"}], "Invalid column name"),
        ([{"op": "add", "name": "volume", "type": "money"}], "Unknown type"),
        ([{"op": "add", "name": "volume", "type": "decimal(40,2)"}], "Unknown type"),
        ([{"op": "add", "name": "symbol", "type": "long"}], "already a column symbol"),
        ([{"op": "rename", "name": "symbol", "to": "close_usd"}], "already a column close_usd"),
        ([{"op": "rename", "name": "nope", "to": "x"}], "no column nope"),
        ([{"op": "widen", "name": "close_usd", "type": "float"}], "cannot change from double to float"),
        ([{"op": "widen", "name": "symbol", "type": "long"}], "cannot change from string to long"),
        ([{"op": "drop", "name": "symbol"}, {"op": "rename", "name": "symbol", "to": "x"}], "More than one change"),
        ([{"op": "drop", "name": n} for n in ("symbol", "close_usd", "private_note")], "at least one column"),
    ],
)
def test_what_cannot_work_is_refused(env, call, changes, why):  # noqa: F811
    for path in ("/check", ""):
        r = _change(call, *changes, path=path)
        assert r.status_code == 422 and why in r.json()["detail"], r.text
    assert _id(call) == 0


def test_roles_and_changes_by_someone_else(env, call):  # noqa: F811
    add = {"op": "add", "name": "volume", "type": "long"}
    assert _change(call, add, role="analyst").status_code == 403
    assert _change(call, add, path="/check", role="analyst").status_code == 403
    assert _change(call, add).status_code == 200
    r = call(changes=[{**add, "name": "other"}], schema_id=0)
    assert r.status_code == 409 and "changed meanwhile" in r.json()["detail"]


def test_uses_have_to_be_accepted_and_writers_are_named(env, call):  # noqa: F811
    from openlakehouse.db import LineageEdge, SavedQuery, session_scope

    with session_scope() as db:
        db.add(SavedQuery(name="Closes", sql=f"SELECT close_usd FROM {L}", created_by="ana"))
        db.add(LineageEdge(source="slv_x.y", target="gld_markets.daily_close", pipeline="loader", step="s", run_id="r"))
        db.commit()
    rename = {"op": "rename", "name": "close_usd", "to": "close"}
    seen = _change(call, rename, path="/check").json()
    assert [u["name"] for u in seen["used_by"]] == ["Closes"] and "loader" in seen["written_by"]
    assert _change(call, {"op": "drop", "name": "private_note"}, path="/check").json()["used_by"] == []
    r = _change(call, rename)
    assert r.status_code == 409 and "Still used by Closes" in r.json()["detail"]
    assert _change(call, rename, accept_uses=True).status_code == 200


def test_the_columns_of_a_model_come_from_its_sql(env, call):  # noqa: F811
    from openlakehouse.db import Project, SqlModel, session_scope

    with session_scope() as db:
        proj = Project(name="p", created_by="ana")
        db.add(proj)
        db.flush()
        db.add(
            SqlModel(project_id=proj.id, name="daily_close", namespace="gld_markets", sql="SELECT 1", created_by="a")
        )
        db.commit()
    assert call(method="GET", role="viewer").json()["built_by_model"] is True
    r = _change(call, {"op": "add", "name": "volume", "type": "long"})
    assert r.status_code == 409 and "change its SQL instead" in r.json()["detail"]


def test_no_way_back_once_wider_values_were_written(env):  # noqa: F811
    from openlakehouse import table_columns as tc

    schema = pa.schema([("id", pa.int32()), ("x", pa.string())])
    tbl = env["cat"].create_table("gld_markets.ids", schema=schema)
    tbl.append(pa.table({"id": pa.array([1], pa.int32()), "x": ["a"]}))
    tc.apply(tbl, [tc.WidenColumn(op="widen", name="id", type="long")])
    assert tc.earlier(tbl)[0]["blocked"] is None
    tbl.append(pa.table({"id": [2**40], "x": ["b"]}))
    assert "do not fit in int" in tc.earlier(tbl)[0]["blocked"]
    with pytest.raises(tc.ColumnError, match="Going back is not possible"):
        tc.restore(tbl, 0)


def test_columns_that_the_layout_needs_stay(env):  # noqa: F811
    from openlakehouse import table_columns as tc

    data = pa.table({"day": ["d1"], "x": [1]})
    tbl = env["cat"].create_table("gld_markets.parts", schema=data.schema)
    with tbl.update_spec() as spec:
        spec.add_identity("day")
    tbl.append(data)
    with pytest.raises(tc.ColumnError, match="partitions the table"):
        tc.apply(tbl, [tc.DropColumn(op="drop", name="day")])
    tc.apply(tbl, [tc.RenameColumn(op="rename", name="day", to="date")])
    assert _rows(env, "gld_markets.parts") == [{"date": "d1", "x": 1}]


def test_a_connected_app_asks_and_the_person_sees_what_breaks(apps):  # noqa: F811
    from openlakehouse.db import SavedQuery, session_scope

    def approve(rid):
        return apps["client"].post(f"/api/actions/{rid}/approve", headers=_bearer(apps)).json()

    tok = connect(apps)
    where = {"namespace": "gld_markets", "table": "daily_close", "reason": "clearer names"}
    rename = {"op": "rename", "name": "close_usd", "to": "close"}
    for bad, why in (
        ([{"op": "rename", "name": "close_usd"}], "invalid change"),
        ([{"op": "drop", "name": "nope"}], "no column nope"),
    ):
        out = tool(apps, tok, "request_column_changes", **where, changes=bad)["result"]
        assert out["isError"] and why in out["content"][0]["text"]
    first = tool(apps, tok, "request_column_changes", **where, changes=[rename])["result"]["structuredContent"]
    assert apps["cat"].load_table("gld_markets.daily_close").schema().column_names == ["symbol", "close_usd"]
    with session_scope() as db:
        db.add(SavedQuery(name="Closes", sql=f"SELECT close_usd FROM {L}", created_by="ana"))
        db.commit()
    # The person saw no uses, and now there is one: they have to decide again with that in view.
    out = approve(first["id"])
    assert out["status"] == "failed" and "Closes started to use" in out["result"]["error"]
    second = tool(apps, tok, "request_column_changes", **where, changes=[rename])["result"]["structuredContent"]
    listed = apps["client"].get("/api/actions?status=pending", headers=_bearer(apps)).json()
    assert [u["name"] for u in listed[0]["payload"]["used_by"]] == ["Closes"]
    assert approve(second["id"])["status"] == "approved"
    assert apps["cat"].load_table("gld_markets.daily_close").schema().column_names == ["symbol", "close"]


def _bearer(connected):
    return {"Authorization": f"Bearer {connected['sessions']['ana']}"}
