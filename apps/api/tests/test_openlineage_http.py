"""OpenLineage HTTP transport against a local HTTP server: delivery, errors, timeouts, and that an
export failure is recorded on the run but never fails it."""

from __future__ import annotations

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from openlakehouse.pipelines import openlineage
from sqlalchemy import select


class _Sink:
    def __init__(self, status: int = 201, delay: float = 0.0) -> None:
        self.status, self.delay, self.events, self.paths = status, delay, [], []
        sink = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802 — stdlib API
                body = self.rfile.read(int(self.headers["Content-Length"]))
                time.sleep(sink.delay)
                sink.paths.append((self.path, self.headers.get("Content-Type")))
                sink.events.append(json.loads(body))
                self.send_response(sink.status)
                self.end_headers()
                self.wfile.write(b'{"error":"nope"}' if sink.status >= 300 else b"")

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/api/v1/lineage"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def sink():
    s = _Sink()
    yield s
    s.close()


EVENT = {"eventType": "COMPLETE", "job": {"namespace": "openlakehouse", "name": "p.s"}, "run": {"runId": "x"}}


def test_emit_posts_json(sink):
    assert openlineage.emit(EVENT, url=sink.url) is None
    assert sink.events == [EVENT]
    assert sink.paths == [("/api/v1/lineage", "application/json")]


def test_emit_reports_http_errors(sink):
    sink.status = 500
    err = openlineage.emit(EVENT, url=sink.url)
    assert err and err.startswith("HTTP 500")


def test_emit_reports_unreachable_endpoint():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again: nothing listens there
    err = openlineage.emit(EVENT, url=f"http://127.0.0.1:{port}/api/v1/lineage", timeout=2)
    assert err and "ConnectError" in err


def test_emit_times_out(sink):
    sink.delay = 2
    t0 = time.monotonic()
    err = openlineage.emit(EVENT, url=sink.url, timeout=0.3)
    assert err and "Timeout" in err and time.monotonic() - t0 < 1.5


def test_emit_is_noop_without_url(monkeypatch):
    monkeypatch.delenv("OLH_OPENLINEAGE_URL", raising=False)
    assert openlineage.emit(EVENT) is None


def _ctx(control_db, monkeypatch, url: str):
    from openlakehouse.config import get_settings
    from openlakehouse.db import PipelineRun, session_scope
    from openlakehouse.pipelines.execution import StepContext

    monkeypatch.setenv("OLH_OPENLINEAGE_URL", url)
    monkeypatch.setenv("OLH_OPENLINEAGE_TIMEOUT_S", "0.5")
    get_settings.cache_clear()
    with session_scope() as db:
        run = PipelineRun(pipeline="p", params={}, triggered_by="t", status="running")
        db.add(run)
        db.commit()
        run_id = run.id
    ctx = StepContext(run_id, "p", {})
    ctx.current_step = "s"
    return ctx


def test_step_lineage_is_stored_and_exported(control_db, monkeypatch, sink):
    ctx = _ctx(control_db, monkeypatch, sink.url)
    ctx.lineage(["brz_a.raw"], ["slv_a.t"])
    with control_db.session_scope() as s:
        stored = s.scalars(select(control_db.OpenLineageEvent)).one().payload
    assert sink.events == [stored]
    assert stored["inputs"] == [{"namespace": "polaris://lakehouse", "name": "brz_a.raw"}]


def test_export_failure_is_logged_and_does_not_raise(control_db, monkeypatch, sink):
    sink.status = 503
    ctx = _ctx(control_db, monkeypatch, sink.url)
    ctx.lineage(["brz_a.raw"], ["slv_a.t"])  # must not raise
    with control_db.session_scope() as s:
        assert s.scalars(select(control_db.LineageEdge)).one().target == "slv_a.t"
        assert len(s.scalars(select(control_db.OpenLineageEvent)).all()) == 1
        logs = s.scalars(select(control_db.RunLog).where(control_db.RunLog.level == "WARN")).all()
    assert len(logs) == 1 and "OpenLineage export" in logs[0].message and "HTTP 503" in logs[0].message
