"""Following a PostgreSQL table (ADR-0200): the log's messages, and the whole way against a real database."""

import os
import struct

import psycopg
import pytest
from openlakehouse.connections import ResolvedConnection
from openlakehouse_connectors import changes, pipelines
from openlakehouse_connectors.params import ParamError
from openlakehouse_connectors.pipelines import ConnectorError, ingest_changes

STEP = ingest_changes.steps[0].fn


# ------------------------------------------------------------------------------------ messages


def _row(*values):
    out = struct.pack(">h", len(values))
    for v in values:
        out += v if isinstance(v, bytes) else b"t" + struct.pack(">i", len(v)) + v.encode()
    return out


def _relation(oid, name, *columns, schema=b"public"):
    m = b"R" + struct.pack(">I", oid) + schema + b"\0" + name + b"\0d" + struct.pack(">h", len(columns))
    return m + b"".join(b"\0" + c + b"\0" + struct.pack(">Ii", 25, -1) for c in columns)


def _on(kind, oid, body):
    return kind + struct.pack(">I", oid) + body


BEGIN = b"B" + struct.pack(">QqI", 1, 0, 7)
COMMIT = b"C\0" + struct.pack(">QQq", 1, (2 << 32) + 255, 0)
ORDERS = _relation(5, b"orders", b"note", b"id")


def _read(*messages, key=("id",)):
    return changes.read([BEGIN, *messages, COMMIT], "public", "orders", list(key))


def test_keys_of_new_changed_and_deleted_rows():
    found = _read(
        ORDERS,
        _on(b"I", 5, b"N" + _row("first", "1")),
        _on(b"U", 5, b"N" + _row(b"u", "2")),  # a long note that did not change
        _on(b"U", 5, b"K" + _row(b"n", "3") + b"N" + _row("moved", "30")),  # another key: both count
        _on(b"D", 5, b"K" + _row(b"n", "4")),
    )
    assert found.keys == {("1",), ("2",), ("3",), ("30",), ("4",)}
    assert found.end == "2/FF" and not found.emptied


def test_other_tables_do_not_count():
    found = _read(
        _relation(6, b"orders", b"note", b"id", schema=b"archive"),
        _on(b"I", 6, b"N" + _row("x", "1")),
        b"T" + struct.pack(">ib", 1, 0) + struct.pack(">I", 6),
    )
    assert not found.keys and not found.emptied and found.end == "2/FF"


def test_truncate_among_several_tables():
    assert _read(ORDERS, b"T" + struct.pack(">ib", 2, 0) + struct.pack(">II", 6, 5)).emptied


def test_a_key_that_is_not_there_is_an_error():
    with pytest.raises(ParamError, match="without its key"):
        _read(ORDERS, _on(b"I", 5, b"N" + _row("x", b"n")))
    with pytest.raises(ParamError, match="leaves out the key"):
        _read(ORDERS, key=("id", "line"))


@pytest.mark.parametrize(
    ("bad", "says"),
    [
        ({"table": None}, "table is required"),
        ({"connection": None}, "connection is required"),
        ({"table": "a; drop"}, "table must be"),
        ({"publication": 'x"y'}, "publication must match"),
        ({"target_namespace": "gld_x"}, "Bronze namespace"),
    ],
)
def test_parameters(bad, says):
    good = {"connection": "c", "table": "orders", "target_namespace": "brz_x", "target_table": "orders"}
    ingest_changes.resolve_params(good)
    with pytest.raises(ValueError, match=says):
        ingest_changes.resolve_params({**good, **bad})


# ------------------------------------------------------------------------------------ a real database

PG = os.environ.get("OLH_CONNECTORS_TEST_PG")  # host:port:password of a PostgreSQL with wal_level=logical
real = pytest.mark.skipif(not PG, reason="set OLH_CONNECTORS_TEST_PG=host:port:password (wal_level=logical)")
READER_PW = "reader-not-for-production"  # pragma: allowlist secret


@pytest.fixture
def source(monkeypatch):
    host, port, pw = PG.split(":")
    c = psycopg.connect(host=host, port=port, user="postgres", password=pw, dbname="postgres", autocommit=True)
    c.execute("SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE slot_name LIKE 'olh_%'")
    c.execute("DROP PUBLICATION IF EXISTS openlakehouse")
    c.execute("DROP TABLE IF EXISTS orders, lines, other")
    c.execute(
        "CREATE TABLE orders (id bigint PRIMARY KEY, customer uuid DEFAULT gen_random_uuid(), amount numeric(10,2), "
        "note text, at timestamptz DEFAULT now())"
    )
    c.execute("INSERT INTO orders SELECT i, gen_random_uuid(), i * 1.5, 'n' || i FROM generate_series(1, 300) i")
    c.execute("CREATE TABLE lines (day date, code varchar(9), part numeric(6,2), n int, PRIMARY KEY (day, code, part))")
    c.execute(
        "INSERT INTO lines SELECT date '2026-01-01' + i % 7, 'c''' || i, i / 4.0, i FROM generate_series(1, 50) i"
    )
    c.execute("CREATE TABLE other (id int PRIMARY KEY)")
    c.execute("DO $$ BEGIN CREATE ROLE follower LOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$")
    c.execute(f"ALTER ROLE follower REPLICATION PASSWORD '{READER_PW}'")
    c.execute("GRANT SELECT ON orders, lines, other TO follower")
    c.execute("CREATE PUBLICATION openlakehouse FOR TABLE orders, lines, other")
    config = {"host": host, "port": int(port), "database": "postgres", "username": "follower"}
    conn = ResolvedConnection("pg", "postgres", config, READER_PW)
    monkeypatch.setattr(pipelines, "resolve", lambda name: conn)
    yield c
    c.close()


def _run(make_ctx, run_id="r1", **given):
    base = {"connection": "pg", "table": "orders", "target_namespace": "brz_db", "target_table": "orders"}
    ctx = make_ctx(ingest_changes.resolve_params({**base, **given}), run_id=run_id)
    return STEP(ctx), ctx


def _same(catalog, c, table="orders"):
    """Bronze has the same rows as the source, value by value."""
    ours = catalog.load_table(f"brz_db.{table}").scan().to_arrow()
    names = [d.name for d in c.execute(f"SELECT * FROM {table} LIMIT 0").description]
    plain = lambda v: str(v) if type(v).__name__ == "UUID" else v  # noqa: E731
    theirs = [tuple(map(plain, r)) for r in c.execute(f"SELECT * FROM {table}").fetchall()]
    got = [tuple(r[n] for n in names) for r in ours.select(names).to_pylist()]
    assert sorted(got, key=str) == sorted(theirs, key=str)
    return len(got)


def _slots(c):
    return c.execute("SELECT slot_name FROM pg_replication_slots WHERE slot_name LIKE 'olh_%'").fetchall()


@real
def test_follow_inserts_updates_deletes_and_new_keys(make_ctx, catalog, source):
    out, _ = _run(make_ctx)
    assert out.rows_in == 300 and out.message == "copied the whole table: 300 rows" and _same(catalog, source) == 300
    out, _ = _run(make_ctx, "r2")
    assert out.rows_in == 0 and out.message == "no changes"
    source.execute("INSERT INTO orders (id, amount) VALUES (301, 7), (302, 8)")
    source.execute("UPDATE orders SET amount = -1 WHERE id = 5")
    source.execute("UPDATE orders SET id = 1000 WHERE id = 6")
    source.execute("DELETE FROM orders WHERE id IN (7, 8, 302)")
    out, ctx = _run(make_ctx, "r3")
    assert out.message == "3 rows changed or new, 4 deleted" and _same(catalog, source) == 299
    assert ctx.edges[0][1] == ["brz_db.orders"]
    fresh = catalog.load_table("brz_db.orders").scan(row_filter="_batch_id == 'r3'").to_arrow()
    assert sorted(fresh["id"].to_pylist()) == [5, 301, 1000]
    source.execute("DELETE FROM orders WHERE id > 100")  # nothing but deletions
    out, _ = _run(make_ctx, "r4")
    assert out.rows_out == 0 and _same(catalog, source) == 99 - 2


@real
def test_a_run_that_stops_half_way_loses_nothing(make_ctx, catalog, source, monkeypatch):
    _run(make_ctx)
    source.execute("DELETE FROM orders WHERE id = 1")
    call = changes._call

    def stops(con, query, **binds):
        if "advance" in query:
            raise RuntimeError("the machine stopped")
        return call(con, query, **binds)

    monkeypatch.setattr(changes, "_call", stops)
    with pytest.raises(ConnectorError, match="machine stopped"):
        _run(make_ctx, "r2")
    monkeypatch.setattr(changes, "_call", call)
    source.execute("INSERT INTO orders (id) VALUES (1)")
    _run(make_ctx, "r3")
    assert _same(catalog, source) == 300


@real
def test_key_of_several_columns(make_ctx, catalog, source):
    _run(make_ctx, table="public.lines", target_table="lines")
    source.execute("UPDATE lines SET n = 0 WHERE n < 10")
    source.execute("DELETE FROM lines WHERE n BETWEEN 20 AND 29")
    out, _ = _run(make_ctx, "r2", table="public.lines", target_table="lines")
    assert out.message == "9 rows changed or new, 10 deleted" and _same(catalog, source, "lines") == 40


@real
def test_new_column_truncate_and_many_changes_copy_the_table(make_ctx, catalog, source, monkeypatch):
    _run(make_ctx)
    source.execute("ALTER TABLE orders ADD COLUMN place text DEFAULT 'here'")
    source.execute("UPDATE orders SET amount = 0 WHERE id = 1")
    out, _ = _run(make_ctx, "r2")
    assert out.message == "copied the whole table: 300 rows" and _same(catalog, source) == 300
    monkeypatch.setattr(changes, "FULL_COPY_FROM", 10)
    source.execute("UPDATE orders SET amount = 1")
    out, _ = _run(make_ctx, "r3")
    assert out.message.startswith("copied") and _same(catalog, source) == 300
    source.execute("TRUNCATE orders")
    out, _ = _run(make_ctx, "r4")
    assert _same(catalog, source) == 0
    source.execute("INSERT INTO orders (id) VALUES (1), (2)")
    _run(make_ctx, "r5")
    assert _same(catalog, source) == 2


@real
def test_long_logs_are_read_in_parts(make_ctx, catalog, source, monkeypatch):
    _run(make_ctx)
    monkeypatch.setattr(changes, "AT_ONCE", 20)
    for i in range(1, 30):
        source.execute("UPDATE orders SET amount = %s WHERE id <= 5", (i,))
    out, _ = _run(make_ctx, "r2")
    assert out.rows_in > 5 and _same(catalog, source) == 300


@real
def test_the_log_of_other_tables_is_let_go(make_ctx, source):
    _run(make_ctx)
    kept = "SELECT pg_current_wal_lsn() - confirmed_flush_lsn FROM pg_replication_slots WHERE slot_name LIKE 'olh_%'"
    source.execute("INSERT INTO other SELECT generate_series(1, 20000)")
    assert source.execute(kept).fetchone()[0] > 1_000_000
    _run(make_ctx, "r2")
    assert source.execute(kept).fetchone()[0] < 10_000


@real
def test_stop_and_start_again(make_ctx, catalog, source):
    _run(make_ctx)
    assert len(_slots(source)) == 1
    out, _ = _run(make_ctx, "r2", stop=True)
    assert "stopped following" in out.message and not _slots(source)
    source.execute("DELETE FROM orders WHERE id = 9")
    out, ctx = _run(make_ctx, "r3")
    assert out.message.startswith("copied") and _same(catalog, source) == 299 and len(_slots(source)) == 1
    source.execute("SELECT pg_drop_replication_slot(slot_name) FROM pg_replication_slots WHERE slot_name LIKE 'olh_%'")
    source.execute("DELETE FROM orders WHERE id = 10")
    out, ctx = _run(make_ctx, "r4")
    assert any("no longer has all changes" in m for _, m in ctx.logs) and _same(catalog, source) == 298


@real
def test_messages_say_what_to_do(make_ctx, catalog, source):
    def fails(says, **given):
        with pytest.raises(ConnectorError, match=says):
            _run(make_ctx, **given)
        assert not _slots(source)  # a slot nobody reads would fill the database's disk

    fails("no table public.nope", table="nope")
    fails("CREATE PUBLICATION nobody FOR TABLE public.orders", publication="nobody")
    source.execute("ALTER PUBLICATION openlakehouse DROP TABLE orders")
    fails("ALTER PUBLICATION openlakehouse ADD TABLE public.orders")
    source.execute("ALTER PUBLICATION openlakehouse ADD TABLE orders WHERE (id > 5)")
    fails("has a filter")
    source.execute("ALTER PUBLICATION openlakehouse SET TABLE orders, other")
    fails("no rows yet", table="other", target_table="other")
    source.execute("ALTER ROLE follower NOREPLICATION")
    fails("ALTER ROLE <user> REPLICATION")
    source.execute("ALTER ROLE follower REPLICATION")
    source.execute("ALTER TABLE orders DROP CONSTRAINT orders_pkey")
    fails("has no primary key")
    source.execute("ALTER TABLE orders ADD PRIMARY KEY (id)")
    _run(make_ctx)
    with pytest.raises(ConnectorError, match="holds something else"):
        _run(make_ctx, "r2", table="lines")


@real
def test_equal_after_changes_during_the_copy_and_the_runs(make_ctx, catalog, source):
    import random
    import threading

    stop = threading.Event()

    def shop():
        pick = random.Random(7)  # noqa: S311
        with psycopg.connect(source.info.dsn, password=source.info.password, autocommit=True) as c:
            while not stop.is_set():
                i = pick.randrange(1, 400)
                c.execute(
                    "INSERT INTO orders (id, amount) VALUES (%s, 1) ON CONFLICT (id) DO UPDATE SET amount = 2", (i,)
                )
                c.execute("DELETE FROM orders WHERE id = %s", (pick.randrange(1, 400),))
                c.execute("UPDATE orders SET id = id + 1000 WHERE id = %s", (pick.randrange(1, 400),))
                c.execute("DELETE FROM orders WHERE id > 1000")

    worker = threading.Thread(target=shop)
    worker.start()
    try:
        for i in range(5):
            _run(make_ctx, f"r{i}")
    finally:
        stop.set()
        worker.join()
    out, _ = _run(make_ctx, "last")
    assert out.rows_in and _same(catalog, source) > 10


@real
@pytest.mark.parametrize(
    ("kind", "one", "two"),
    [
        ("smallint", "1", "2"),
        ("bigint", "1", "9007199254740993"),
        ("text", "'a,\"b\" {c}'", "'NULL'"),
        ("char(5)", "'ab'", "'c'"),
        ("uuid", "'00000000-0000-0000-0000-0000000000AB'", "'00000000-0000-0000-0000-000000000002'"),
        ("numeric(12,4)", "1.5", "-2"),
        ("date", "'2026-01-31'", "'1969-02-01'"),
        ("timestamp", "'2026-01-31 10:11:12.123456'", "'2026-01-31'"),
        ("timestamptz", "'2026-01-31 10:11:12.5+05:30'", "'2026-07-01 00:00+02'"),
    ],
)
def test_each_type_of_key(make_ctx, catalog, source, kind, one, two):
    source.execute("DROP TABLE other")
    source.execute(f"CREATE TABLE other (id {kind} PRIMARY KEY, n int)")
    source.execute(f"INSERT INTO other VALUES ({one}, 1), ({two}, 2)")
    source.execute("GRANT SELECT ON other TO follower")
    source.execute("ALTER PUBLICATION openlakehouse ADD TABLE other")
    _run(make_ctx, table="other", target_table="other")
    source.execute(f"UPDATE other SET n = 10 WHERE id = {one}")
    source.execute(f"DELETE FROM other WHERE id = {two}")
    out, _ = _run(make_ctx, "r2", table="other", target_table="other")
    left = catalog.load_table("brz_db.other").scan().to_arrow()
    assert out.message == "1 rows changed or new, 1 deleted" and left["n"].to_pylist() == [10]
