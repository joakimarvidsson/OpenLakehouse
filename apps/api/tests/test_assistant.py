"""Workspace assistant (ADR-0030): context selection, reply parsing, validation, repair, and the API."""

from __future__ import annotations

import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from openlakehouse import assistant
from openlakehouse.lakehouse import catalog

TABLES = [
    ("brz_markets", "raw_ohlcv"),
    ("slv_markets", "ohlcv_daily"),
    ("gld_markets", "fct_daily_features"),
    ("gld_sales", "fct_orders"),
]
COLUMNS = {
    "fct_daily_features": [("symbol", "string"), ("trade_date", "date"), ("close", "double"), ("ret_1d", "double")],
    "fct_orders": [("order_id", "long"), ("amount", "double")],
    "ohlcv_daily": [("symbol", "string"), ("close", "double")],
    "raw_ohlcv": [("payload", "string")],
}


def test_rank_tables_prefers_pinned_then_overlap_then_gold():
    q = "average daily close per symbol from features"
    assert assistant.rank_tables(q, TABLES, [], 2) == [
        ("gld_markets", "fct_daily_features"),
        ("slv_markets", "ohlcv_daily"),
    ]
    assert assistant.rank_tables(q, TABLES, ["gld_sales.fct_orders"], 2)[0] == ("gld_sales", "fct_orders")
    # Pinned tables that do not exist (or are not readable) are ignored rather than trusted.
    assert ("gld_x", "secret") not in assistant.rank_tables(q, TABLES, ["gld_x.secret"], 10)
    assert len(assistant.rank_tables(q, TABLES, [], 10)) == len(TABLES)
    assert assistant.rank_tables("orders amount", TABLES, [], 1) == [("gld_sales", "fct_orders")]
    # "count" and "rows" say what to do, not what about: a table of counts does not come first for them.
    assert assistant.rank_tables("count rows of orders", [*TABLES, ("gld_x", "row_counts")], [], 1) == [
        ("gld_sales", "fct_orders")
    ]


def test_a_word_that_only_a_column_has_finds_its_table(monkeypatch):
    """With more Gold tables than fit in the prompt, "count rows per symbol" got eight others, first by the alphabet."""
    others = [(f"gld_a{i}", "fct_day") for i in range(12)]
    monkeypatch.setattr(assistant, "list_all_tables", lambda: [*others, ("gld_b", "fct_gone"), *TABLES])
    asked = []

    def load(ns, t):
        asked.append(t)
        if t == "fct_gone":
            raise OSError("no file")
        return COLUMNS.get(t, [("day", "date")])

    monkeypatch.setattr(assistant, "load_columns", load)
    picked = assistant.gather_context("count rows per symbol", [], 8)
    assert [t.name for t in picked[:2]] == ["fct_daily_features", "ohlcv_daily"] and len(picked) == 8
    assert picked[0].columns == COLUMNS["fct_daily_features"]
    assert len(asked) == 17  # each once


def test_a_table_that_was_just_opened_is_not_opened_again_to_find_it(monkeypatch):
    """Reading 400 tables for each question took longer than the answer. The columns the model gets are read now."""

    class Table:
        def __init__(self, *names):
            self.names = names

        def schema(self):
            return SimpleNamespace(fields=[SimpleNamespace(name=n, field_type="string") for n in self.names])

    opened = []

    class Catalog:
        def load_table(self, name):
            opened.append(name)
            return Table("place", "harvest") if name == "gld_farm.fct_year" else Table("day")

    tables = [("gld_farm", "fct_year"), *((f"gld_a{i}", "fct_day") for i in range(12))]
    monkeypatch.setattr(assistant, "list_all_tables", lambda: tables)
    monkeypatch.setattr(catalog, "get_catalog", lambda access: Catalog())
    catalog.reset_catalog_cache()
    try:
        assert assistant.gather_context("harvest of a place", [], 1)[0].fqn.endswith("gld_farm.fct_year")
        assert len(opened) == 13
        catalog.remember_columns("gld_farm", "fct_year", [(c, "string") for c in ("place", "harvest", "dropped_since")])
        opened.clear()
        picked = assistant.gather_context("harvest of a place", [], 1)
        assert opened == ["gld_farm.fct_year"]
        assert [c for c, _ in picked[0].columns] == ["place", "harvest"]
        # Old knowledge is still good for finding the table, and is renewed behind the question.
        monkeypatch.setattr(catalog, "_COLUMNS_TTL", 0)
        opened.clear()
        learned = []
        monkeypatch.setattr(assistant, "learn_columns", lambda: learned.append(1))
        assert assistant.gather_context("harvest of a place", [], 1)[0].fqn.endswith("gld_farm.fct_year")
        assert opened == ["gld_farm.fct_year"] and learned
        catalog.reset_catalog_cache()  # as when a schema becomes restricted
        assert catalog.known_columns("gld_farm", "fct_year") is None
    finally:
        catalog.reset_catalog_cache()


def test_columns_are_read_ahead_once_at_a_time(monkeypatch):
    opened, go = [], threading.Event()

    def load(ns, table):
        go.wait(5)
        opened.append(table)
        if table == "gone":
            raise RuntimeError("no such table")
        return []

    monkeypatch.setattr(assistant, "list_all_tables", lambda: [("a", "one"), ("a", "gone"), ("a", "two")])
    monkeypatch.setattr(assistant, "load_columns", load)
    first = assistant.learn_columns()
    assert first and assistant.learn_columns() is None
    go.set()
    first.join(5)
    assert sorted(opened) == ["gone", "one", "two"]

    def down():
        raise RuntimeError("the catalog is down")

    monkeypatch.setattr(assistant, "list_all_tables", down)
    again = assistant.learn_columns()
    again.join(5)
    last = assistant.learn_columns()  # a failure does not block the next try
    assert last
    last.join(5)


def test_only_new_tables_are_read_after_a_run(monkeypatch):
    opened = []
    monkeypatch.setattr(assistant, "list_all_tables", lambda: [("a", "old"), ("a", "new")])
    monkeypatch.setattr(assistant, "load_columns", lambda ns, table: opened.append(table) or [])
    monkeypatch.setattr(catalog, "_columns", {("a", "old"): (-1e9, [("day", "date")])})
    assistant.learn_columns(new_only=True).join(5)
    assert opened == ["new"]
    assistant.learn_columns().join(5)
    assert sorted(opened) == ["new", "new", "old"]


def test_the_tables_of_an_answer_are_read_at_once_and_before_those_read_ahead(monkeypatch):
    """ADR-0261: everything was read an hour ago, as after a long run. The eight tables of the answer are read together,
    and the hundreds that are read again for the next question wait until then."""
    reading, most, order, lock = [0], [0], [], threading.Lock()

    def load(ns, table):
        with lock:
            reading[0] += 1
            most[0] = max(most[0], reading[0])
            order.append(threading.current_thread().name.split("_")[0])
        time.sleep(0.1)
        with lock:
            reading[0] -= 1
        return catalog.remember_columns(ns, table, [("day", "date")])

    tables = [(f"gld_a{i}", "fct_day") for i in range(200)]
    old = time.monotonic() - 3600
    monkeypatch.setattr(assistant, "list_all_tables", lambda: tables)
    monkeypatch.setattr(assistant, "load_columns", load)
    monkeypatch.setattr(assistant.semantic, "learn", lambda: None)
    monkeypatch.setattr(assistant.joins, "known", dict)
    monkeypatch.setattr(catalog, "_columns", {t: (old, [("day", "date")]) for t in tables})
    ahead = assistant.learn_columns()  # as another question started it a moment ago
    time.sleep(0.05)
    started = time.monotonic()
    picked = assistant.gather_context("rows by day", [], 8)
    took = time.monotonic() - started
    assert len(picked) == 8 and took < 0.45, f"{took:.2f} s: one after the other would be 0.8 s"
    mine = [i for i, who in enumerate(order) if who == "question"]
    assert len(mine) == 8 and mine == list(range(mine[0], mine[0] + 8)), "nothing read ahead started in between"
    ahead.join(20)
    assert all(catalog.is_recent(*t) for t in tables), "the reading ahead goes on after the question"
    assert assistant._nobody_asks.is_set()


def test_a_slow_search_for_the_tables_of_a_question_is_told_with_its_steps(monkeypatch, caplog):
    """A quick one says nothing above debug. A slow one names the step that took the time."""
    tables = [(f"gld_a{i}", "fct_day") for i in range(20)]
    wait = [0.0]

    def load(ns, table):
        time.sleep(wait[0])
        return catalog.remember_columns(ns, table, [("day", "date")])

    monkeypatch.setattr(assistant, "list_all_tables", lambda: tables)
    monkeypatch.setattr(assistant, "load_columns", load)
    monkeypatch.setattr(assistant.semantic, "learn", lambda: None)
    monkeypatch.setattr(assistant.joins, "known", dict)
    monkeypatch.setattr(assistant, "_SLOW_S", 0.3)
    monkeypatch.setattr(catalog, "_columns", {t: (time.monotonic(), [("day", "date")]) for t in tables})
    with caplog.at_level("DEBUG", logger=assistant.__name__):
        assistant.gather_context("rows by day", [], 4)
        quick = [r for r in caplog.records if "finding the tables" in r.message]
        assert [r.levelname for r in quick] == ["DEBUG"]
        caplog.clear()
        wait[0] = 0.4
        assistant.gather_context("rows by day", [], 4)
    (slow,) = [r for r in caplog.records if "finding the tables" in r.message]
    assert slow.levelname == "WARNING"
    steps = dict(re.findall(r"(\w+) (\d+\.\d+) s[,)]", slow.getMessage()))
    assert list(steps) == ["list", "known", "unknown", "rank", "read"], slow.getMessage()
    assert (
        float(steps["read"]) >= 0.4 > float(steps["rank"]) and "20 tables, 20 with known columns" in slow.getMessage()
    )


def test_a_question_does_not_wait_for_the_columns_of_all_tables(monkeypatch):
    """A few hundred tables that arrived a moment ago: those that fit by their names are read first."""
    go = threading.Event()

    def load(ns, table):
        if table != "fct_harvest":
            go.wait(20)
        return [("day", "date")]

    tables = [*((f"gld_a{i}", "fct_day") for i in range(40)), ("gld_farm", "fct_harvest")]
    monkeypatch.setattr(assistant, "list_all_tables", lambda: tables)
    monkeypatch.setattr(assistant, "load_columns", load)
    monkeypatch.setattr(assistant, "_PATIENCE_S", 0.2)
    monkeypatch.setattr(catalog, "_columns", {})
    started = time.monotonic()
    try:
        picked = assistant.gather_context("the harvest", [], 1)
    finally:
        go.set()
    assert picked[0].fqn.endswith("gld_farm.fct_harvest") and picked[0].columns == [("day", "date")]
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(
    ("reply", "sql", "expl"),
    [
        ('{"sql": "SELECT 1", "explanation": "one"}', "SELECT 1", "one"),
        ('Sure!\n```json\n{"sql": "SELECT 2", "explanation": "two"}\n```', "SELECT 2", "two"),
        (
            "<think>hmm {not json}</think>\n```sql\nSELECT 3\n```\nThis returns three.",
            "SELECT 3",
            "This returns three.",
        ),
        ("SELECT 4", "SELECT 4", ""),
        ('{"sql": "", "explanation": "No table has prices"}', "", "No table has prices"),
    ],
)
def test_parse_reply(reply, sql, expl):
    assert assistant.parse_reply(reply) == (sql, expl)


ALLOWED = {"lakehouse.gld_markets.fct_daily_features"}


@pytest.mark.parametrize("engine", ["duckdb", "trino"])
def test_validate(engine):
    ok = "SELECT symbol, avg(close) FROM lakehouse.gld_markets.fct_daily_features GROUP BY 1"
    assert assistant.validate(ok, engine, ALLOWED) is None
    cte = "WITH x AS (SELECT * FROM lakehouse.gld_markets.fct_daily_features) SELECT * FROM x LIMIT 5"
    assert assistant.validate(cte, engine, ALLOWED) is None
    assert "SELECT" in assistant.validate("DELETE FROM lakehouse.gld_markets.fct_daily_features", engine, ALLOWED)
    assert "one statement" in assistant.validate(
        "SELECT 1 FROM lakehouse.gld_markets.fct_daily_features; SELECT 2", engine, ALLOWED
    )
    assert "Unknown" in assistant.validate("SELECT * FROM lakehouse.gld_sales.fct_orders", engine, ALLOWED)
    assert "Unknown" in assistant.validate("SELECT * FROM fct_daily_features", engine, ALLOWED)
    assert "Unknown" in assistant.validate("SELECT * FROM read_csv('/etc/passwd')", engine, ALLOWED)
    assert "no lakehouse table" in assistant.validate("SELECT 1", engine, ALLOWED)
    assert assistant.validate("", engine, ALLOWED) is not None


# ---- a fake OpenAI-compatible model server -----------------------------------------------------------------------


class FakeModel:
    def __init__(self):
        self.replies: list[str] = []
        self.requests: list[dict] = []
        self.status = 200
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def _handler(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
                content = fake.replies.pop(0) if fake.replies else '{"sql": "", "explanation": ""}'
                data = json.dumps({"choices": [{"message": {"role": "assistant", "content": content}}]}).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return H


@pytest.fixture
def env(control_db, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.routers import sql as sql_routes
    from openlakehouse.security import hash_password, issue_token

    model = FakeModel()
    monkeypatch.setenv("OLH_ASSISTANT_URL", model.url)
    monkeypatch.setenv("OLH_ASSISTANT_MODEL", "test-model:1b")
    get_settings.cache_clear()
    sessions = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            sessions[role] = issue_token(u)[0]
        db.commit()
    monkeypatch.setattr(assistant, "list_all_tables", lambda: list(TABLES))
    monkeypatch.setattr(assistant, "load_columns", lambda ns, t: COLUMNS[t])

    def never(*a, **k):
        raise AssertionError("the assistant must never execute SQL")

    monkeypatch.setattr(sql_routes, "query_service", never)
    client = TestClient(create_app(run_startup=False))

    def call(role, path, body=None):
        h = {"Authorization": f"Bearer {sessions[role]}"}
        if body is None:
            return client.get(f"/api/assistant/{path}", headers=h)
        return client.post(f"/api/assistant/{path}", json=body, headers=h)

    yield {"call": call, "model": model}
    model.server.shutdown()
    get_settings.cache_clear()


def _audit(action):
    from openlakehouse.db import AuditEvent, session_scope

    with session_scope() as db:
        return [(e.username, e.outcome, e.resource, e.detail) for e in db.query(AuditEvent).filter_by(action=action)]


GOOD = json.dumps(
    {
        "sql": "SELECT symbol, avg(close) AS avg_close FROM lakehouse.gld_markets.fct_daily_features GROUP BY symbol;",
        "explanation": "Average close per symbol.",
    }
)


def test_suggest_sql_sends_schemas_not_rows_and_never_executes(env):
    env["model"].replies = [GOOD]
    r = env["call"]("analyst", "sql", {"question": "average close per symbol"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["valid"] is True and out["error"] is None and out["attempts"] == 1
    assert out["sql"].endswith("GROUP BY symbol")  # trailing semicolon removed
    assert out["explanation"] == "Average close per symbol."
    assert out["model"] == "test-model:1b"
    assert out["tables"][0] == "lakehouse.gld_markets.fct_daily_features"
    req = env["model"].requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["body"]["model"] == "test-model:1b" and req["body"]["temperature"] == 0
    assert req["auth"] is None
    system = req["body"]["messages"][0]["content"]
    assert "lakehouse.gld_markets.fct_daily_features(symbol string, trade_date date" in system
    assert req["body"]["messages"][1] == {"role": "user", "content": "average close per symbol"}
    assert _audit("assistant.sql") == [
        ("analyst", "allowed", "average close per symbol", "valid=True attempts=1 model=test-model:1b")
    ]


def test_invalid_answer_gets_one_repair_round(env):
    bad = json.dumps({"sql": "DELETE FROM lakehouse.gld_markets.fct_daily_features", "explanation": "x"})
    env["model"].replies = [bad, GOOD]
    out = env["call"]("analyst", "sql", {"question": "average close per symbol"}).json()
    assert out["valid"] is True and out["attempts"] == 2
    repair = env["model"].requests[1]["body"]["messages"]
    assert repair[-2] == {"role": "assistant", "content": bad}
    assert "rejected: Only SELECT queries" in repair[-1]["content"]


def test_still_invalid_after_repair_is_returned_flagged(env):
    other = json.dumps({"sql": "SELECT * FROM lakehouse.gld_hr.salaries", "explanation": "x"})
    env["model"].replies = [other, other]
    out = env["call"]("analyst", "sql", {"question": "salaries please"}).json()
    assert out["valid"] is False and out["attempts"] == 2
    assert "lakehouse.gld_hr.salaries" in out["error"]


def test_model_can_say_the_tables_cannot_answer(env):
    env["model"].replies = ['{"sql": "", "explanation": "No table holds weather data."}']
    out = env["call"]("analyst", "sql", {"question": "weather in Paris"}).json()
    assert out == {**out, "sql": "", "valid": False, "error": None, "explanation": "No table holds weather data."}
    assert out["attempts"] == 1


def test_pinned_tables_and_api_key(env, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_ASSISTANT_API_KEY", "k-123")  # pragma: allowlist secret
    get_settings.cache_clear()
    env["model"].replies = [
        json.dumps({"sql": "SELECT sum(amount) FROM lakehouse.gld_sales.fct_orders", "explanation": ""})
    ]
    out = env["call"]("analyst", "sql", {"question": "total", "tables": ["gld_sales.fct_orders"]}).json()
    assert out["valid"] is True and out["tables"][0] == "lakehouse.gld_sales.fct_orders"
    assert env["model"].requests[0]["auth"] == "Bearer k-123"
    r = env["call"]("analyst", "sql", {"question": "total", "tables": ["../etc"]})
    assert r.status_code == 422


def test_the_status_says_what_goes_to_cloud_fallbacks(env, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_ASSISTANT_FALLBACKS", "openrouter")
    monkeypatch.setenv("OLH_ASSISTANT_OPENROUTER_API_KEY", "k")  # pragma: allowlist secret
    for allowed, said in (("false", "only as long as no rows were read"), ("true", "receive the same")):
        monkeypatch.setenv("OLH_ASSISTANT_CLOUD_ROWS", allowed)
        get_settings.cache_clear()
        assert said in env["call"]("viewer", "status").json()["agent_sends"]


def test_roles_status_and_errors(env, monkeypatch):
    from openlakehouse.config import get_settings
    from openlakehouse.routers import assistant as routes

    def capability():
        from openlakehouse.capabilities import capabilities_with_runtime

        return next(c for c in capabilities_with_runtime() if c["feature"].startswith("AI-assisted SQL"))

    assert capability()["active"] is True and capability()["runtime"]["model"] == "test-model:1b"
    st = env["call"]("viewer", "status").json()
    assert st["configured"] is True and st["executes_sql"] is False and st["endpoint_host"] == "127.0.0.1"
    assert "never table rows" in st["sends"]
    assert "with rows of tables that you can read" in st["agent_sends"]
    assert env["call"]("viewer", "sql", {"question": "anything"}).status_code == 403
    assert env["call"]("viewer", "explain", {"sql": "SELECT 1"}).status_code == 403
    assert env["call"]("engineer", "sql", {"question": "x"}).status_code == 422  # too short

    env["model"].status = 500
    r = env["call"]("analyst", "sql", {"question": "average close"})
    assert r.status_code == 502 and "HTTP 500" in r.json()["detail"]
    env["model"].status = 200

    assert routes._SLOTS.acquire(blocking=False) and routes._SLOTS.acquire(blocking=False)
    try:
        assert env["call"]("analyst", "sql", {"question": "average close"}).status_code == 429
    finally:
        routes._SLOTS.release()
        routes._SLOTS.release()

    monkeypatch.setenv("OLH_ASSISTANT_URL", "http://127.0.0.1:9/v1")
    get_settings.cache_clear()
    r = env["call"]("analyst", "sql", {"question": "average close"})
    assert r.status_code == 502 and "unreachable" in r.json()["detail"]

    monkeypatch.delenv("OLH_ASSISTANT_URL")
    get_settings.cache_clear()
    assert env["call"]("viewer", "status").json()["configured"] is False
    assert capability()["active"] is False and capability()["status"] == "implemented"
    assert env["call"]("analyst", "sql", {"question": "average close"}).status_code == 503


def test_explain_uses_only_referenced_table_schemas(env):
    env["model"].replies = ["<think>...</think>Returns the average close for each symbol."]
    sql = "SELECT symbol, avg(close) FROM lakehouse.gld_markets.fct_daily_features GROUP BY 1"
    r = env["call"]("analyst", "explain", {"sql": sql})
    assert r.status_code == 200
    assert r.json() == {
        "explanation": "Returns the average close for each symbol.",
        "model": "test-model:1b",
        "provider": "local",
    }
    system = env["model"].requests[0]["body"]["messages"][0]["content"]
    assert "fct_daily_features(symbol string" in system and "fct_orders" not in system
    assert _audit("assistant.explain")[0][:2] == ("analyst", "allowed")
