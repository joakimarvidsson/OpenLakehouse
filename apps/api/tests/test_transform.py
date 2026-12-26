"""SQL models (ADR-0026): compilation, DAG ordering, data tests, materialization, ownership and the HTTP API."""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
import pytest
from fastapi.testclient import TestClient
from openlakehouse import transform as tf
from openlakehouse.lakehouse.query import QueryService
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse.security import Principal

# ------------------------------------------------------------------ compile / plan


def M(name: str, sql: str, ns: str = "mdl_demo", tests: list[dict[str, Any]] | None = None) -> tf.ModelDef:
    return tf.ModelDef(name, ns, sql, tests=tuple(tf.DataTest.parse(t) for t in tests or []))


def test_refs_compile_to_qualified_tables_and_order_is_topological():
    models = [
        M("daily_summary", "SELECT symbol, avg(ret) AS r FROM {{ ref('clean') }} GROUP BY 1"),
        M("clean", "SELECT symbol, ret FROM lakehouse.slv_markets.bars WHERE ret IS NOT NULL"),
        M("top", "SELECT * FROM {{ref(\"daily_summary\")}} d JOIN {{ ref('clean') }} c USING (symbol)"),
    ]
    planned = tf.plan(models)
    assert [p.model.name for p in planned] == ["clean", "daily_summary", "top"]
    top = planned[2]
    assert top.depends_on == ["daily_summary", "clean"]
    assert "lakehouse.mdl_demo.daily_summary" in top.compiled and "{{" not in top.compiled
    assert planned[0].sources == ["slv_markets.bars"]
    assert set(top.sources) == {"mdl_demo.daily_summary", "mdl_demo.clean"}


def test_select_upstream_and_downstream():
    models = [
        M("a", "SELECT 1 AS x"),
        M("b", "SELECT * FROM {{ ref('a') }}"),
        M("c", "SELECT * FROM {{ ref('b') }}"),
        M("d", "SELECT 2 AS y"),
    ]
    assert [p.model.name for p in tf.plan(models, "b")] == ["a", "b"]
    assert [p.model.name for p in tf.plan(models, "+b")] == ["b", "c"]
    assert [p.model.name for p in tf.plan(models, "+d +c")] == ["c", "d"]
    assert [p.model.name for p in tf.plan(models, "a +c")] == ["a", "c"]
    assert len(tf.plan(models, " ")) == 4
    with pytest.raises(tf.ModelError, match="no model named"):
        tf.plan(models, "a zzz")


@pytest.mark.parametrize(
    ("models", "match"),
    [
        ([M("a", "SELECT * FROM {{ ref('b') }}"), M("b", "SELECT * FROM {{ ref('a') }}")], "cycle"),
        ([M("a", "SELECT * FROM {{ ref('a') }}")], "itself"),
        ([M("a", "SELECT * FROM {{ ref('nope') }}")], "unknown model"),
        ([M("a", "DELETE FROM lakehouse.slv_markets.bars")], "SELECT statement"),
        ([M("a", "SELECT 1; DROP TABLE lakehouse.slv_markets.bars")], "exactly one SELECT"),
        ([M("a", "CREATE TABLE lakehouse.x.y AS SELECT 1")], "SELECT statement"),
        ([M("a", "SELECT {{ var('x') }}")], "only"),
        ([M("a", "SELECT {% if true %}1{% endif %}")], "only"),
        ([M("a", "SELECT 1"), M("a", "SELECT 2")], "duplicate"),
        ([M("a", "SELECT * FROM {{ ref('Bad-Name') }}")], "model names"),
    ],
)
def test_invalid_graphs_are_refused(models, match):
    with pytest.raises(tf.ModelError, match=match):
        tf.plan(models)


@pytest.mark.parametrize("ns", ["slv_markets", "brz_x", "gld_markets", "sys", "olh_internal", "main", "Bad", "1x"])
def test_reserved_or_invalid_namespaces_are_refused(ns):
    with pytest.raises(tf.ModelError):
        tf.validate_namespace(ns)


def test_default_namespace():
    assert tf.default_namespace("Markets Research 2026!") == "mdl_markets_research_2026"
    tf.validate_namespace(tf.default_namespace("x"))


@pytest.mark.parametrize(
    ("raw", "match"),
    [
        ({"type": "nope"}, "unknown data test"),
        ({"type": "not_null"}, "column"),
        ({"type": "not_null", "column": "a; drop"}, "column"),
        ({"type": "min_rows", "min_rows": -1}, "non-negative"),
        ({"type": "accepted_values", "column": "a", "values": []}, "1 to 1000"),
        ({"type": "expression", "expression": "1; DROP TABLE x"}, "';'"),
        ({"type": "expression", "expression": "x > 0 -- "}, "comments"),
        ({"type": "expression", "expression": "x >"}, "parse"),
        ({"type": "unique", "column": "a", "extra": 1}, "unknown data test fields"),
    ],
)
def test_invalid_data_tests_are_refused(raw, match):
    with pytest.raises(tf.ModelError, match=match):
        tf.DataTest.parse(raw)


def test_data_tests_on_arrow():
    data = pa.table({"id": [1, 2, 2, None], "side": ["buy", "sell", "buy", "hold"], "px": [1.0, 2.0, -1.0, 3.0]})

    def run(raw):
        return tf.run_test(tf.DataTest.parse(raw), data)[0]

    assert not run({"type": "not_null", "column": "id"})
    assert run({"type": "not_null", "column": "side"})
    assert not run({"type": "unique", "column": "id"})
    assert run({"type": "unique", "column": "side"}) is False
    assert run({"type": "unique", "column": "px"})
    assert not run({"type": "accepted_values", "column": "side", "values": ["buy", "sell"]})
    assert run({"type": "accepted_values", "column": "side", "values": ["buy", "sell", "hold"]})
    assert run({"type": "min_rows", "min_rows": 4}) and not run({"type": "min_rows", "min_rows": 5})
    assert not run({"type": "expression", "expression": "px > 0"})
    assert run({"type": "expression", "expression": "px > -5"})
    assert not run({"type": "not_null", "column": "missing"})


def test_normalize_casts_types_iceberg_cannot_store():
    con = duckdb.connect()
    t = con.sql("SELECT 1::UTINYINT AS a, 2::UBIGINT AS b, 3::SMALLINT AS c, NULL AS d, 'x' AS e").to_arrow_table()
    n = tf.normalize(t)
    assert n.schema.field("a").type == pa.int32()
    assert n.schema.field("b").type == pa.int64()
    assert n.schema.field("c").type == pa.int32()
    assert tf.normalize(pa.table({"d": pa.nulls(2)})).schema.field("d").type == pa.string()


# ------------------------------------------------------------------ build (pipeline step) on a local catalog


class FakeCtx:
    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id, self.pipeline = catalog, params, "r1", "sql_models"
        self.logs: list[str] = []
        self.checks: list[dict[str, Any]] = []
        self.edges: list[tuple[list[str], list[str]]] = []

    def sql(self, query: str) -> pa.Table:
        con = duckdb.connect()
        con.execute("ATTACH ':memory:' AS lakehouse")
        for (ns,) in self.catalog.list_namespaces():
            con.execute(f"CREATE SCHEMA IF NOT EXISTS lakehouse.{ns}")
            for ident in self.catalog.list_tables(ns):
                arrow = self.catalog.load_table(ident).scan().to_arrow()
                con.register("_src", arrow)
                con.execute(f"CREATE TABLE lakehouse.{ns}.{ident[-1]} AS SELECT * FROM _src")
                con.unregister("_src")
        return con.sql(query).to_arrow_table()

    def log(self, message: str, level: str = "INFO") -> None:
        self.logs.append(message)

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False) -> bool:
        self.checks.append({"table": table, "check": check, "passed": passed, "warn_only": warn_only})
        return passed

    def lineage(self, sources, targets) -> None:
        self.edges.append((sources, targets))


@pytest.fixture
def catalog(tmp_path):
    from pyiceberg.catalog.sql import SqlCatalog

    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/cat.db", warehouse=f"file://{tmp_path}/wh")
    cat.create_namespace("slv_markets")
    bars = pa.table(
        {
            "symbol": ["AAA", "AAA", "BBB", "BBB", "CCC"],
            "trade_date": [dt.date(2024, 1, d) for d in (2, 3, 2, 3, 2)],
            "close": [10.0, 11.0, 20.0, 19.0, 5.0],
        }
    )
    cat.create_table("slv_markets.bars", schema=bars.schema).append(bars)
    return cat


MODELS = [
    M(
        "symbol_stats",
        "SELECT symbol, count(*) AS days, avg(close) AS avg_close FROM {{ ref('bars_clean') }} GROUP BY symbol",
        tests=[{"type": "unique", "column": "symbol"}, {"type": "min_rows", "min_rows": 1}],
    ),
    M(
        "bars_clean",
        "SELECT symbol, trade_date, close FROM lakehouse.slv_markets.bars WHERE close > 0",
        tests=[{"type": "not_null", "column": "symbol"}],
    ),
]


def _loader(models):
    return lambda project: ("p1", list(models))


def test_build_materializes_in_order_with_lineage_and_snapshots(catalog):
    ctx = FakeCtx(catalog, {"project": "demo"})
    out = tf.build(ctx, loader=_loader(MODELS))
    assert out.rows_out == 5 + 3
    stats = catalog.load_table("mdl_demo.symbol_stats")
    assert stats.properties[tf.MODEL_PROPERTY] == "p1/symbol_stats"
    rows = {r["symbol"]: r["days"] for r in stats.scan().to_arrow().to_pylist()}
    assert rows == {"AAA": 2, "BBB": 2, "CCC": 1}
    assert ctx.edges == [
        (["slv_markets.bars"], ["mdl_demo.bars_clean"]),
        (["mdl_demo.bars_clean"], ["mdl_demo.symbol_stats"]),
    ]
    assert all(c["passed"] for c in ctx.checks) and len(ctx.checks) == 3

    # A rebuild is a new snapshot (time travel keeps the old one); schema evolves additively.
    first = stats.current_snapshot().snapshot_id
    evolved = [
        MODELS[1],
        M(
            "symbol_stats",
            "SELECT symbol, count(*) AS days, max(close) AS max_close FROM {{ ref('bars_clean') }} GROUP BY 1",
        ),
    ]
    tf.build(FakeCtx(catalog, {"project": "demo"}), loader=_loader(evolved))
    stats = catalog.load_table("mdl_demo.symbol_stats")
    assert stats.current_snapshot().snapshot_id != first
    assert {f.name for f in stats.schema().fields} == {"symbol", "days", "avg_close", "max_close"}
    got = stats.scan().to_arrow()
    assert got.num_rows == 3 and got["avg_close"].null_count == 3
    assert stats.scan(snapshot_id=first).to_arrow()["avg_close"].null_count == 0


def test_failing_test_writes_nothing_and_stops_downstream(catalog):
    bad = [
        M(
            "bars_clean",
            "SELECT symbol, close FROM lakehouse.slv_markets.bars",
            tests=[{"type": "unique", "column": "symbol"}],
        ),
        M("symbol_stats", "SELECT symbol, count(*) AS n FROM {{ ref('bars_clean') }} GROUP BY 1"),
    ]
    with pytest.raises(DataQualityError, match="was not written"):
        tf.build(FakeCtx(catalog, {"project": "demo"}), loader=_loader(bad))
    assert ("mdl_demo",) not in catalog.list_namespaces() or not catalog.list_tables("mdl_demo")


def test_warn_only_tests_do_not_block(catalog):
    models = [
        M(
            "bars_clean",
            "SELECT * FROM lakehouse.slv_markets.bars",
            tests=[{"type": "unique", "column": "symbol", "warn_only": True}],
        )
    ]
    out = tf.build(FakeCtx(catalog, {"project": "demo"}), loader=_loader(models))
    assert "1 warning test(s) failed" in out.message
    assert catalog.load_table("mdl_demo.bars_clean").scan().to_arrow().num_rows == 5


def test_dry_run_writes_nothing(catalog):
    tf.build(FakeCtx(catalog, {"project": "demo", "dry_run": True}), loader=_loader(MODELS[1:]))
    assert ("mdl_demo",) not in catalog.list_namespaces()


def test_model_never_overwrites_a_table_it_does_not_own(catalog):
    catalog.create_namespace("mdl_demo")
    t = pa.table({"x": [1]})
    catalog.create_table("mdl_demo.bars_clean", schema=t.schema).append(t)
    with pytest.raises(tf.ModelError, match="not owned"):
        tf.build(FakeCtx(catalog, {"project": "demo"}), loader=_loader(MODELS[1:]))
    assert catalog.load_table("mdl_demo.bars_clean").scan().to_arrow().to_pylist() == [{"x": 1}]
    # Another project's model with the same table is refused too.
    tf.build(FakeCtx(catalog, {"project": "demo"}), loader=lambda p: ("p2", [M("other", "SELECT 1 AS a")]))
    with pytest.raises(tf.ModelError, match="not owned"):
        tf.build(FakeCtx(catalog, {"project": "demo"}), loader=lambda p: ("p3", [M("other", "SELECT 2 AS a")]))


def test_pipeline_params_are_validated():
    with pytest.raises(ValueError, match="project"):
        tf.pipeline.resolve_params({})
    with pytest.raises(tf.ModelError):
        tf.pipeline.resolve_params({"project": "x", "select": "Bad Name"})
    assert tf.pipeline.resolve_params({"project": "x", "select": "+a"})["select"] == "+a"


# ------------------------------------------------------------------ HTTP API


class _LocalEngine:
    def __init__(self, con):
        self.con = con

    def cursor(self):
        return self.con.cursor()


@pytest.fixture
def client(control_db, monkeypatch):
    from openlakehouse.main import create_app
    from openlakehouse.routers import models as models_router
    from openlakehouse.security import current_principal

    con = duckdb.connect(":memory:")
    con.execute("ATTACH ':memory:' AS lakehouse")
    con.execute("CREATE SCHEMA lakehouse.slv_markets")
    con.execute(
        "CREATE TABLE lakehouse.slv_markets.bars AS SELECT * FROM (VALUES ('AAA', 1.0), ('BBB', 2.0)) t(symbol, close)"
    )
    svc = QueryService()
    monkeypatch.setattr(svc, "_engine", lambda access, environment="prod": _LocalEngine(con))
    monkeypatch.setattr(models_router, "query_service", lambda: svc)
    submitted: list[tuple[str, dict[str, Any], str]] = []

    class _Runner:
        def submit(self, name, params, user, **kw):
            from openlakehouse.db import PipelineRun, session_scope

            resolved = tf.pipeline.resolve_params(params)
            submitted.append((name, resolved, user))
            with session_scope() as s:
                run = PipelineRun(pipeline=name, params=resolved, triggered_by=user, status="queued", trigger="manual")
                s.add(run)
                s.commit()
                return run.id

    monkeypatch.setattr(models_router, "runner", lambda: _Runner())
    with control_db.session_scope() as s:
        s.add(control_db.Project(id="p1", name="Demo", created_by="eng"))
        s.commit()
    app = create_app(run_startup=False)
    who = {"p": Principal("eng", "eng", "engineer")}
    app.dependency_overrides[current_principal] = lambda: who["p"]
    tc = TestClient(app)

    def as_(role: str) -> TestClient:
        who["p"] = Principal(role, role, role)
        return tc

    tc.as_ = as_
    tc.submitted = submitted
    yield tc
    con.close()


def test_api_crud_graph_preview_and_build(client):
    base = "/api/projects/Demo/models"
    r = client.post(
        base,
        json={
            "name": "clean",
            "sql": "SELECT * FROM lakehouse.slv_markets.bars",
            "tests": [{"type": "not_null", "column": "symbol"}],
        },
    )
    assert r.status_code == 201, r.text
    assert r.json()["table"] == "mdl_demo.clean"
    r = client.post(base, json={"name": "stats", "sql": "SELECT count(*) AS n FROM {{ ref('clean') }}"})
    assert r.status_code == 201 and r.json()["depends_on"] == ["clean"]
    assert client.post(base, json={"name": "stats", "sql": "SELECT 1"}).status_code == 409

    g = client.get("/api/projects/p1/models-graph").json()
    assert g["order"] == ["clean", "stats"]
    assert "lakehouse.mdl_demo.clean" in g["models"][1]["compiled_sql"]

    p = client.as_("analyst").post(f"{base}/clean/preview", json={"limit": 10})
    assert p.status_code == 200, p.text
    assert p.json()["row_count"] == 2

    b = client.as_("engineer").post(f"{base}/build", json={"select": "stats"})
    assert b.status_code == 202, b.text
    assert client.submitted[-1] == (
        "sql_models",
        {"project": "p1", "select": "stats", "dry_run": False, "full_refresh": False},
        "engineer",
    )

    # Edits that would break the graph are refused and nothing changes.
    assert client.put(f"{base}/clean", json={"sql": "SELECT * FROM {{ ref('stats') }}"}).status_code == 422
    assert client.put(f"{base}/clean", json={"sql": "DROP TABLE lakehouse.slv_markets.bars"}).status_code == 422
    assert client.get(f"{base}/clean").json()["sql"] == "SELECT * FROM lakehouse.slv_markets.bars"
    assert client.post(base, json={"name": "x", "namespace": "slv_markets", "sql": "SELECT 1"}).status_code == 422
    assert client.post(base, json={"name": "y", "sql": "SELECT 1", "tests": [{"type": "bogus"}]}).status_code == 422

    # A referenced model cannot be deleted; delete leaf first.
    assert client.delete(f"{base}/clean").status_code == 409
    assert client.delete(f"{base}/stats").status_code == 204
    assert client.delete(f"{base}/clean").status_code == 204
    assert client.get(base).json() == []
    assert client.post(f"{base}/build", json={}).status_code == 422


def test_api_roles(client):
    base = "/api/projects/Demo/models"
    assert client.post(base, json={"name": "clean", "sql": "SELECT 1 AS a"}).status_code == 201
    v = client.as_("viewer")
    assert v.get(base).status_code == 200
    assert v.get("/api/projects/Demo/models-graph").status_code == 200
    assert v.post(f"{base}/clean/preview", json={}).status_code == 403
    assert v.post(base, json={"name": "b", "sql": "SELECT 1"}).status_code == 403
    a = client.as_("analyst")
    assert a.put(f"{base}/clean", json={"sql": "SELECT 2"}).status_code == 403
    assert a.delete(f"{base}/clean").status_code == 403
    assert a.post(f"{base}/build", json={}).status_code == 403
    assert client.get("/api/projects/nope/models").status_code == 404


def test_project_delete_removes_model_definitions(client, control_db):
    assert client.post("/api/projects/Demo/models", json={"name": "clean", "sql": "SELECT 1 AS a"}).status_code == 201
    assert client.as_("admin").delete("/api/projects/p1").status_code == 204
    with control_db.session_scope() as s:
        assert s.query(control_db.SqlModel).count() == 0


# ------------------------------------------------------------------ incremental models

INC_SQL = """SELECT symbol, trade_date, close FROM lakehouse.slv_markets.bars
{% if is_incremental() %} WHERE trade_date > (SELECT max(trade_date) FROM {{ this }}) {% endif %}"""


def Inc(sql: str = INC_SQL, keys: tuple[str, ...] = ()) -> tf.ModelDef:
    return tf.ModelDef("bars_inc", "mdl_demo", sql, materialization="incremental", unique_key=keys)


def test_incremental_compiles_both_variants_and_excludes_itself_from_sources():
    (p,) = tf.plan([Inc()])
    assert "is_incremental" not in p.compiled and "WHERE trade_date" not in p.compiled
    assert "lakehouse.mdl_demo.bars_inc" in p.compiled_incremental
    assert p.sources == ["slv_markets.bars"]
    with pytest.raises(tf.ModelError, match="only"):
        tf.plan([M("t", "SELECT * FROM {{ this }}")])  # {{ this }} is for incremental models only


@pytest.mark.parametrize(
    ("mat", "keys", "match"),
    [
        ("view", [], "materialization"),
        ("table", ["id"], "only applies"),
        ("incremental", ["a b"], "invalid"),
        ("incremental", ["a", "a"], "distinct"),
    ],
)
def test_invalid_materialization(mat, keys, match):
    with pytest.raises(tf.ModelError, match=match):
        tf.validate_materialization(mat, keys)


def _append_bars(catalog, rows):
    t = catalog.load_table("slv_markets.bars")
    t.append(pa.Table.from_pylist(rows, schema=t.schema().as_arrow()))


def test_incremental_append_adds_only_new_rows(catalog):
    model = Inc()
    tf.build(FakeCtx(catalog, {"project": "demo"}), loader=_loader([model]))
    assert catalog.load_table("mdl_demo.bars_inc").scan().to_arrow().num_rows == 5
    _append_bars(catalog, [{"symbol": "AAA", "trade_date": dt.date(2024, 1, 4), "close": 12.0}])
    ctx = FakeCtx(catalog, {"project": "demo"})
    out = tf.build(ctx, loader=_loader([model]))
    assert out.rows_out == 1 and any("appended 1 rows" in m for m in ctx.logs)
    assert catalog.load_table("mdl_demo.bars_inc").scan().to_arrow().num_rows == 6
    # Nothing new: no write.
    ctx = FakeCtx(catalog, {"project": "demo"})
    tf.build(ctx, loader=_loader([model]))
    assert any("unchanged 0 rows" in m for m in ctx.logs)
    # Full refresh rebuilds from scratch.
    tf.build(FakeCtx(catalog, {"project": "demo", "full_refresh": True}), loader=_loader([model]))
    assert catalog.load_table("mdl_demo.bars_inc").scan().to_arrow().num_rows == 6


def test_incremental_merge_updates_and_inserts_on_unique_key(catalog):
    sql = """SELECT symbol, max(trade_date) AS last_date, last(close ORDER BY trade_date) AS last_close
    FROM lakehouse.slv_markets.bars
    {% if is_incremental() %} WHERE trade_date >= (SELECT max(last_date) FROM {{ this }}) {% endif %}
    GROUP BY symbol"""
    model = Inc(sql, ("symbol",))
    tf.build(FakeCtx(catalog, {"project": "demo"}), loader=_loader([model]))
    _append_bars(
        catalog,
        [
            {"symbol": "AAA", "trade_date": dt.date(2024, 1, 4), "close": 12.0},
            {"symbol": "DDD", "trade_date": dt.date(2024, 1, 4), "close": 7.0},
        ],
    )
    ctx = FakeCtx(catalog, {"project": "demo"})
    tf.build(ctx, loader=_loader([model]))
    assert any("merged" in m and "1 inserted" in m for m in ctx.logs), ctx.logs
    got = {r["symbol"]: r["last_close"] for r in catalog.load_table("mdl_demo.bars_inc").scan().to_arrow().to_pylist()}
    assert got == {"AAA": 12.0, "BBB": 19.0, "CCC": 5.0, "DDD": 7.0}


def test_incremental_merge_refuses_duplicate_keys_in_a_batch(catalog):
    model = Inc(keys=("symbol",))
    tf.build(FakeCtx(catalog, {"project": "demo", "full_refresh": True}), loader=_loader([model]))
    _append_bars(
        catalog,
        [
            {"symbol": "AAA", "trade_date": dt.date(2024, 1, 4), "close": 12.0},
            {"symbol": "AAA", "trade_date": dt.date(2024, 1, 5), "close": 13.0},
        ],
    )
    before = catalog.load_table("mdl_demo.bars_inc").current_snapshot().snapshot_id
    with pytest.raises(tf.ModelError, match="share a unique_key"):
        tf.build(FakeCtx(catalog, {"project": "demo"}), loader=_loader([model]))
    assert catalog.load_table("mdl_demo.bars_inc").current_snapshot().snapshot_id == before


def test_api_incremental_fields(client):
    base = "/api/projects/Demo/models"
    body = {
        "name": "inc",
        "sql": INC_SQL.replace("bars_inc", "inc"),
        "materialization": "incremental",
        "unique_key": ["symbol"],
    }
    r = client.post(base, json=body)
    assert r.status_code == 201, r.text
    assert r.json()["materialization"] == "incremental" and r.json()["unique_key"] == ["symbol"]
    g = client.get("/api/projects/Demo/models-graph").json()["models"][0]
    assert "lakehouse.mdl_demo.inc" in g["compiled_incremental_sql"]
    # A table model cannot keep incremental templating; switching both clears the key.
    assert client.put(f"{base}/inc", json={"materialization": "table"}).status_code == 422
    r = client.put(f"{base}/inc", json={"materialization": "table", "sql": "SELECT 1 AS symbol"})
    assert r.status_code == 200 and r.json()["unique_key"] == []
    assert client.put(f"{base}/inc", json={"unique_key": ["x"]}).status_code == 422
    assert client.post(base, json={**body, "name": "bad", "materialization": "view"}).status_code == 422
    r = client.post(f"{base}/build", json={"full_refresh": True})
    assert r.status_code == 202 and client.submitted[-1][1]["full_refresh"] is True
