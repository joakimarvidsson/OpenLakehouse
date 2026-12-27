"""People are told about failed runs and alerts outside the platform (ADR-0202)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient
from openlakehouse import notify
from openlakehouse.main import create_app
from openlakehouse.security import Principal, current_principal

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=UTC)


@pytest.fixture
def receiver(monkeypatch):
    """A real web server that keeps what it gets. Only here may messages go to this machine."""
    got, answer = [], {"status": 200}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.path, dict(self.headers), body))
            self.send_response(answer["status"])
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(notify, "_check_host", lambda *a, **k: None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield f"http://127.0.0.1:{server.server_port}", got, answer
    server.shutdown()
    server.server_close()


@pytest.fixture
def call(control_db):
    app = create_app(run_startup=False)
    client = TestClient(app, base_url="https://lake.example.org")

    def _call(method="GET", path="", role="admin", scope="session", **body):
        app.dependency_overrides[current_principal] = lambda: Principal(role, role, role, scope=scope)
        return client.request(method, f"/api/notify-targets{path}", **({"json": body} if body else {}))

    return _call


def _run(db, when=NOW, **values):
    row = {"pipeline": "eia_power", "status": "failed", "trigger": "schedule", "triggered_by": "eng", "attempt": 1}
    with db.session_scope() as s:
        r = db.PipelineRun(**{**row, "max_retries": 0, "finished_at": when, "error": "password of 10.1.2.3", **values})
        s.add(r)
        s.commit()
        return r.id


def _target(call, db, url, since=NOW - timedelta(hours=2), **body):
    r = call("POST", **{"name": "Team", "kind": "webhook", "url": url, "events": ["run_failed", "alert"], **body})
    assert r.status_code == 201, r.text
    with db.session_scope() as s:
        s.get(db.NotifyTarget, r.json()["id"]).since = since
        s.commit()
    return r.json()


def _tell(monkeypatch, now=NOW):
    monkeypatch.setattr(notify._pool, "submit", lambda fn, i: (notify.deliver(i, now), notify._inflight.discard(i)))
    return len(notify.tell(now))


def test_a_failed_run_is_told_once_with_a_link_and_no_data(call, control_db, receiver, monkeypatch):
    url, got, _ = receiver
    key = base64.b64encode(b"a key of the receiver").decode()
    t = _target(call, control_db, f"{url}/hook", secret=f"whsec_{key}")
    run = _run(control_db)
    _run(control_db, when=NOW + timedelta(minutes=1), error="password of 10.9.9.9")  # the same failure again
    _run(control_db, trigger="manual")  # somebody is looking at it
    _run(control_db, max_retries=2)  # will be tried again
    _run(control_db, status="succeeded")
    _run(control_db, pipeline="old", when=NOW - timedelta(hours=1, minutes=5))
    assert _tell(monkeypatch) == 1 and _tell(monkeypatch) == 0
    ((path, headers, body),) = got
    said = json.loads(body)
    assert path == "/hook" and said["type"] == "run_failed"
    assert said["data"]["title"] == "The pipeline eia_power failed"
    assert said["data"]["url"] == f"https://lake.example.org/pipelines/runs/{run}"
    assert b"password" not in body and b"eng" not in body
    signed = f"{headers['webhook-id']}.{headers['webhook-timestamp']}.".encode() + body
    want = base64.b64encode(hmac.new(b"a key of the receiver", signed, hashlib.sha256).digest()).decode()
    assert headers["webhook-signature"] == f"v1,{want}"
    (now,) = call().json()
    assert now["id"] == t["id"] and now["last_sent_at"] and now["last_error"] is None
    assert _tell(monkeypatch, NOW + timedelta(days=1)) == 0
    _run(control_db, when=NOW + timedelta(days=1))
    assert _tell(monkeypatch, NOW + timedelta(days=1)) == 1  # it still fails on the next day


def test_what_did_not_arrive_is_tried_again_and_then_given_up(call, control_db, receiver, monkeypatch):
    url, got, answer = receiver
    _target(call, control_db, url)
    _run(control_db)
    answer["status"] = 307  # is not followed: it could lead anywhere
    assert _tell(monkeypatch) == 1 and len(got) == 1
    assert call().json()[0]["last_error"] == "its server answered with HTTP 307"
    assert _tell(monkeypatch, NOW + timedelta(seconds=30)) == 0  # not yet
    answer["status"] = 200
    assert _tell(monkeypatch, NOW + timedelta(minutes=2)) == 1 and call().json()[0]["last_error"] is None
    assert got[0][1]["webhook-id"] == got[1][1]["webhook-id"]  # so that a receiver sees that it is the same

    _run(control_db, pipeline="other")
    answer["status"] = 500
    at, tries = NOW + timedelta(minutes=3), 0
    for _ in range(10):
        tries += _tell(monkeypatch, at)
        at += timedelta(hours=3)
    assert tries == 1 + len(notify.RETRY)
    with control_db.session_scope() as s:
        assert sorted(m.state for m in s.query(control_db.NotifyMessage)) == ["failed", "sent"]


@pytest.mark.parametrize(
    ("kind", "path", "secret", "want", "header"),
    [
        (
            "slack",
            "/services/T0/B0/x",
            None,
            {"text": "*A &lt;b&gt; &amp; c*\nText\n<https://l.example/x|Open>"},
            None,
        ),
        (
            "ntfy",
            "/base/my-topic",
            "tk_1",
            {"topic": "my-topic", "title": "A <b> & c", "message": "Text", "click": "https://l.example/x"},
            "Bearer tk_1",
        ),
    ],
)
def test_each_service_gets_what_it_understands(receiver, kind, path, secret, want, header):
    url, got, _ = receiver
    t = notify.TargetIn(name="x", kind=kind, url=url + path, secret=secret, events=["alert"])
    sealed, shown = notify.seal(t)
    assert shown == "127.0.0.1" and path not in sealed
    notify.send(sealed, notify.Message("1", "alert", "A <b> & c", "Text", "/x", NOW, "https://l.example"))
    ((to, headers, body),) = got
    assert json.loads(body) == want and headers.get("Authorization") == header
    assert to == ("/base" if kind == "ntfy" else path)


def test_mail_is_only_sent_encrypted(monkeypatch):
    said = []

    class Server:
        def __init__(self, host, port, **kw):
            said.append((host, port))

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context):
            said.append(("tls", context.verify_mode.name, context.check_hostname))

        def login(self, user, password):
            said.append((user, password))

        def send_message(self, mail):
            said.append((mail["To"], mail["Subject"], mail.get_content()))

    monkeypatch.setattr(notify.smtplib, "SMTP", Server)
    monkeypatch.setattr(notify, "_check_host", lambda *a, **k: None)
    mail = {"host": "mail.example.org", "username": "lake", "sender": "lake@example.org", "to": ["a@example.org"]}
    t = notify.TargetIn(name="x", kind="email", email=mail, secret="pw", events=["alert"])  # noqa: S106
    sealed, shown = notify.seal(t)
    assert shown == "1 at mail.example.org"
    notify.send(sealed, notify.Message("1", "alert", "Title", "Text", "/x", NOW, "https://l.example"))
    assert said[:3] == [("mail.example.org", 587), ("tls", "CERT_REQUIRED", True), ("lake", "pw")]
    assert said[3] == ("a@example.org", "Title", "Text\n\nhttps://l.example/x\n")


@pytest.mark.parametrize(
    ("ip", "encrypted", "why"),
    [
        ("127.0.0.1", True, "nothing may be sent"),
        ("169.254.169.254", True, "nothing may be sent"),
        ("::ffff:169.254.169.254", True, "nothing may be sent"),
        ("8.8.8.8", False, "needs https"),
        ("8.8.8.8", True, None),
        ("10.0.0.5", False, None),
    ],
)
def test_addresses_nothing_may_be_sent_to(monkeypatch, ip, encrypted, why):
    monkeypatch.setattr(notify.socket, "getaddrinfo", lambda *a, **k: [(0, 0, 0, "", (ip, 443))])
    if why is None:
        return notify._check_host("x.example.org", 443, encrypted)
    with pytest.raises(notify.SendError, match=why):
        notify._check_host("x.example.org", 443, encrypted)


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ({"kind": "webhook"}, "needs a URL"),
        ({"kind": "webhook", "url": "ftp://x.example.org/a-secret"}, "must start with https"),
        (
            {"kind": "webhook", "url": "https://me:a-secret@x.example.org"},  # pragma: allowlist secret
            "hold no user name",
        ),
        (
            {"kind": "ntfy", "url": "https://ntfy.example.org/", "secret": "a-secret"},  # pragma: allowlist secret
            "ends with its name",
        ),
        ({"kind": "email", "secret": "a-secret"}, "needs a mail server"),  # pragma: allowlist secret
        ({"kind": "slack", "url": "https://x.example.org/a-secret", "events": []}, "at least 1 item"),
        (
            {"kind": "email", "email": {"host": "m.example.org", "sender": "a@b", "to": ["a@b\nBcc: a-secret@d"]}},
            "no e-mail address",
        ),
    ],
)
def test_a_wrong_destination_is_explained_without_its_secret(call, body, why):
    r = call("POST", **{"name": "x", "events": ["alert"], **body})
    assert r.status_code == 422 and why in r.text and "a-secret" not in r.text


def test_only_admins_manage_destinations_and_nobody_sees_the_address(call, control_db, receiver, monkeypatch):
    from openlakehouse.routers import notify as routes

    said = []
    monkeypatch.setattr(routes, "audit", lambda *a: said.append(a))
    url, got, answer = receiver
    t = _target(call, control_db, f"{url}/a-secret-path", secret="another-secret")  # noqa: S106
    assert "secret" not in call().text and t["shown"] == "127.0.0.1"
    for role in ("engineer", "analyst", "viewer"):
        assert call(role=role).status_code == 403
        assert call("POST", f"/{t['id']}/test", role=role).status_code == 403
    assert call(scope="nb").status_code == 403
    assert call(path="/for-alerts", role="analyst").json() == ["Team"]
    assert call("POST", name="Team", kind="webhook", url=url, events=["alert"]).status_code == 409
    assert call("POST", f"/{t['id']}/test").json() == {"ok": True, "error": None} and len(got) == 1
    answer["status"] = 404
    assert call("POST", f"/{t['id']}/test").json()["error"] == "its server answered with HTTP 404"
    assert call("PATCH", f"/{t['id']}", enabled=False).json()["enabled"] is False
    assert call(path="/for-alerts", role="analyst").json() == []
    assert call("DELETE", f"/{t['id']}").status_code == 204 and call().json() == []
    assert "notify.target.create" in str(said) and "secret" not in str(said)


def test_nothing_is_told_that_happened_while_it_was_paused(call, control_db, receiver, monkeypatch):
    url, got, _ = receiver
    t = _target(call, control_db, url)
    call("PATCH", f"/{t['id']}", enabled=False)
    now = datetime.now(UTC)
    _run(control_db, when=now - timedelta(minutes=5))
    assert _tell(monkeypatch, now) == 0
    call("PATCH", f"/{t['id']}", enabled=True)
    assert _tell(monkeypatch, now) == 0 and got == []


def test_an_alert_is_told_only_when_its_owner_wants_that(call, control_db, receiver, monkeypatch):
    url, got, _ = receiver
    _target(call, control_db, url)
    with control_db.session_scope() as s:
        for metric, tell in (("salaries", False), ("revenue", True)):
            row = {"owner_id": "u1", "metric": metric, "op": "above", "threshold": 5, "cron": "0 7 * * *"}
            state = {"state": "alert", "state_since": NOW, "value": 12345.0, "next_check_at": NOW}
            s.add(control_db.MetricAlert(**row, **state, tell=tell))
        s.commit()
    assert _tell(monkeypatch) == 1 and _tell(monkeypatch, NOW + timedelta(minutes=30)) == 0
    ((_, _, body),) = got
    assert json.loads(body)["data"]["title"] == "Alert on the metric revenue" and b"12345" not in body


def test_an_answer_is_told_without_the_question_when_its_owner_wants_that(call, control_db, receiver, monkeypatch):
    url, got, _ = receiver
    _target(call, control_db, url, events=["answer"])
    assert call(path="/for-answers", role="viewer").json() == ["Team"]
    assert call(path="/for-alerts", role="analyst").json() == []
    with control_db.session_scope() as s:
        for question, tell, error, chat in (
            ("Who earns most?", False, None, "c1"),
            ("Any failing checks?", True, None, "c2"),
            ("How is Anna doing?", True, "no model", "c3"),
            ("Never asked so far", True, None, None),
        ):
            row = {"owner_id": "u1", "question": question, "cron": "0 7 * * *", "next_run_at": NOW, "tell": tell}
            s.add(control_db.AgentTask(**row, last_run_at=NOW, last_error=error, conversation_id=chat))
        s.commit()
    assert _tell(monkeypatch) == 2 and _tell(monkeypatch, NOW + timedelta(minutes=30)) == 0
    bodies = [body for _, _, body in got]
    assert not any(b"Anna" in b or b"checks" in b or b"no model" in b for b in bodies)
    assert sorted((d["title"], d["url"].split("?")[1]) for d in (json.loads(b)["data"] for b in bodies)) == [
        ("A scheduled question could not be answered", "conversation=c3"),
        ("A scheduled question has an answer", "conversation=c2"),
    ]
