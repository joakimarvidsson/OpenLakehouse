"""Tell people outside the platform that something needs them (ADR-0202).

An admin names the destinations: a webhook, a Slack or Mattermost channel, an ntfy topic or e-mail addresses. What is to
be told is written to a table first and sent from there, so that a restart or a destination that is down loses nothing.
A message says what happened and where to look. It never holds data, an error text or a person's name, because whoever
reads it there may not have an account here.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import smtplib
import socket
import ssl
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import delete, select

from .config import get_settings
from .db import AgentTask, MetricAlert, NotifyMessage, NotifyTarget, PipelineRun, session_scope, utcnow
from .failures import _signature
from .security import audit, decrypt_secret, encrypt_secret

log = logging.getLogger(__name__)

Event = Literal["run_failed", "alert", "answer"]
RECENT = timedelta(hours=1)  # what is older is no news any more, as after the platform was down
RETRY = [timedelta(minutes=m) for m in (1, 5, 30, 120)]
KEEP = timedelta(days=30)
TIMEOUT_S = 10

_pool = ThreadPoolExecutor(2, thread_name_prefix="notify")
_inflight: set[str] = set()
_lock = threading.Lock()


class SendError(Exception):
    """Why a message did not arrive, in words that hold no address and no secret."""


class Email(BaseModel):
    model_config = ConfigDict(extra="forbid")
    host: str = Field(min_length=1, max_length=253, pattern=r"^[A-Za-z0-9.\-]+$")
    port: int = Field(587, ge=1, le=65535)
    security: Literal["starttls", "tls"] = "starttls"
    username: str | None = Field(None, max_length=200)
    sender: str = Field(max_length=254)
    to: list[str] = Field(min_length=1, max_length=20)

    @field_validator("sender", "to")
    @classmethod
    def _address(cls, v: str | list[str]) -> str | list[str]:
        for a in [v] if isinstance(v, str) else v:
            name, at, domain = a.partition("@")
            if not (name and at and domain) or len(a) > 254 or not a.isprintable() or set(a) & set(" ,;<>\"'()"):
                raise ValueError("that is no e-mail address")
        return v


class TargetIn(BaseModel):
    """Where to send. ``url`` counts as a secret, because whoever knows it can write to the channel."""

    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    kind: Literal["webhook", "slack", "ntfy", "email"]
    url: str | None = Field(None, max_length=2000, description="Write-only")
    secret: str | None = Field(None, min_length=1, max_length=1000, description="Write-only")
    email: Email | None = None
    events: list[Event] = Field(min_length=1)

    @model_validator(mode="after")
    def _fits(self) -> TargetIn:
        self.name = self.name.strip()
        if not self.name:
            raise ValueError("a destination needs a name")
        self.events = sorted(set(self.events))
        if self.kind == "email":
            if not self.email or self.url:
                raise ValueError("e-mail needs a mail server, a sender and recipients")
            if bool(self.email.username) != bool(self.secret):
                raise ValueError("a mail server takes a user name and a password, or neither")
            return self
        if self.email or not self.url:
            raise ValueError("this kind of destination needs a URL")
        parts = urlsplit(self.url)
        if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            raise ValueError("the URL must start with https:// or http:// and hold no user name")
        if self.kind == "ntfy" and not parts.path.strip("/"):
            raise ValueError("the URL of an ntfy topic ends with its name, as in https://ntfy.example.org/my-topic")
        if self.kind == "slack" and self.secret:
            raise ValueError("a Slack or Mattermost webhook has its secret in the URL")
        return self


def problems(e: ValidationError) -> str:
    """What is wrong with a destination. The input itself is left out: it holds secrets."""
    return "; ".join(x["msg"].removeprefix("Value error, ") for x in e.errors(include_input=False))


@dataclass(frozen=True)
class Message:
    id: str
    event: str
    title: str
    text: str
    path: str
    at: datetime
    origin: str = ""  # of the workspace as the admin saw it, for links when OLH_PUBLIC_URL is not set

    @property
    def url(self) -> str | None:
        base = get_settings().public_url or self.origin
        return f"{base.rstrip('/')}{self.path}" if base else None


def seal(t: TargetIn) -> tuple[str, str]:
    """The encrypted address, and the part of it that may be shown."""
    shown = f"{len(t.email.to)} at {t.email.host}" if t.email else urlsplit(t.url or "").hostname or ""
    return encrypt_secret(t.model_dump_json(include={"kind", "url", "secret", "email"})), shown


# ---- sending ------------------------------------------------------------------------------------------------------


def _check_host(host: str, port: int, encrypted: bool) -> None:
    """Not to this machine or its cloud's metadata service, and over the internet only encrypted."""
    try:
        found = {ipaddress.ip_address(x[4][0]) for x in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except OSError:
        if encrypted:
            return  # behind a proxy only the proxy may know the name
        raise SendError("the name of its server was not found") from None
    for ip in found:
        ip = getattr(ip, "ipv4_mapped", None) or ip
        if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
            raise SendError("its server is an address that nothing may be sent to")
        if not encrypted and ip.is_global:
            raise SendError("a server on the internet needs https://")


def _post(url: str, content: bytes, headers: dict[str, str]) -> None:
    parts = urlsplit(url)
    secure = parts.scheme == "https"
    _check_host(parts.hostname or "", parts.port or (443 if secure else 80), secure)
    headers = {"Content-Type": "application/json", "User-Agent": "OpenLakehouse", **headers}
    try:
        with httpx.stream("POST", url, content=content, headers=headers, timeout=TIMEOUT_S) as r:
            status = r.status_code  # what it answers is nobody's business here
    except httpx.TimeoutException:
        raise SendError("its server did not answer in time") from None
    except (httpx.HTTPError, httpx.InvalidURL):
        raise SendError("its server could not be reached") from None
    if not 200 <= status < 300:
        raise SendError(f"its server answered with HTTP {status}")


def _signed(secret: str, m: Message, content: bytes) -> dict[str, str]:
    """As in https://www.standardwebhooks.com, so that receivers can check it with a ready-made library."""
    try:
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True) if secret.startswith("whsec_") else None
    except ValueError:
        key = None
    stamp = str(int(utcnow().timestamp()))
    signed = hmac.new(key or secret.encode(), f"{m.id}.{stamp}.".encode() + content, hashlib.sha256).digest()
    return {"webhook-timestamp": stamp, "webhook-signature": f"v1,{base64.b64encode(signed).decode()}"}


def _mail(c: Email, password: str | None, m: Message) -> None:
    _check_host(c.host, c.port, encrypted=True)
    mail = EmailMessage()
    mail["Subject"], mail["From"], mail["To"] = m.title, c.sender, ", ".join(c.to)
    mail["Message-ID"] = f"<{m.id}@openlakehouse>"
    mail.set_content("\n\n".join(x for x in (m.text, m.url) if x))
    tls = ssl.create_default_context()
    try:
        if c.security == "tls":
            server: smtplib.SMTP = smtplib.SMTP_SSL(c.host, c.port, timeout=TIMEOUT_S, context=tls)
        else:
            server = smtplib.SMTP(c.host, c.port, timeout=TIMEOUT_S)
        with server:
            if c.security == "starttls":
                server.starttls(context=tls)
            if c.username and password:
                server.login(c.username, password)
            server.send_message(mail)
    except smtplib.SMTPAuthenticationError:
        raise SendError("its mail server did not accept the user name and password") from None
    except smtplib.SMTPNotSupportedError:
        raise SendError("its mail server offers no encryption or no sign-in") from None
    except smtplib.SMTPException as e:
        raise SendError(f"its mail server refused the message ({type(e).__name__})") from None
    except OSError:
        raise SendError("its mail server could not be reached") from None


def send(sealed: str, m: Message) -> None:
    """Deliver one message. Raises ``SendError``."""
    try:
        c = json.loads(decrypt_secret(sealed))
    except Exception:  # noqa: BLE001 - as after a restore with another key
        raise SendError("its address cannot be read; enter it again") from None
    kind, secret = c["kind"], c.get("secret")
    if kind == "email":
        return _mail(Email(**c["email"]), secret, m)
    headers: dict[str, str] = {}
    url = c["url"]
    if kind == "slack":  # Mattermost reads the same
        plain = [x.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;") for x in (m.title, m.text)]
        body: dict[str, Any] = {"text": f"*{plain[0]}*\n{plain[1]}" + (f"\n<{m.url}|Open>" if m.url else "")}
    elif kind == "ntfy":  # as JSON to the server itself: a header could not hold every title
        url, _, topic = url.rstrip("/").rpartition("/")
        body = {"topic": topic, "title": m.title, "message": m.text, **({"click": m.url} if m.url else {})}
        headers = {"Authorization": f"Bearer {secret}"} if secret else {}
    else:
        body = {"type": m.event, "timestamp": m.at.isoformat()}
        body["data"] = {"title": m.title, "text": m.text, "url": m.url}
        headers = {"webhook-id": m.id}
    content = json.dumps(body, ensure_ascii=False).encode()
    if kind == "webhook" and secret:
        headers |= _signed(secret, m, content)
    _post(url, content, headers)


# ---- what is to be told -------------------------------------------------------------------------------------------


def _failed_runs(db, since: datetime) -> list[dict[str, Any]]:
    """Runs that nobody started by hand and that will not be tried again. The same failure is told once a day."""
    rows = db.scalars(
        select(PipelineRun)
        .where(
            PipelineRun.status == "failed",
            PipelineRun.trigger != "manual",
            PipelineRun.attempt > PipelineRun.max_retries,
            PipelineRun.finished_at >= since,
        )
        .order_by(PipelineRun.finished_at)
    )
    out = []
    for r in rows:
        where = "" if r.environment in (None, "prod") else f" in {r.environment}"
        same = hashlib.sha256(f"{r.pipeline}|{where}|{_signature(r.error)}".encode()).hexdigest()[:24]
        out.append(
            {
                "key": f"run:{same}:{r.finished_at:%Y-%m-%d}",
                "event": "run_failed",
                "title": f"The pipeline {r.pipeline} failed{where}",
                "text": "It was started by a schedule or a trigger and will not be tried again by itself. "
                "The page of the run says why.",
                "path": f"/pipelines/runs/{r.id}",
                "at": r.finished_at,
            }
        )
    return out


def _reached_alerts(db, since: datetime) -> list[dict[str, Any]]:
    """Only those whose owner wants them told: an alert is private otherwise."""
    told = (MetricAlert.tell, MetricAlert.enabled, MetricAlert.state == "alert", MetricAlert.state_since >= since)
    return [
        {
            "key": f"alert:{a.id}:{int(a.state_since.timestamp())}",
            "event": "alert",
            "title": f"Alert on the metric {a.metric}",
            "text": "It reached the limit that was set for it. The page of the metric has the numbers.",
            "path": f"/metrics?metric={quote(a.metric)}",
            "at": a.state_since,
        }
        for a in db.scalars(select(MetricAlert).where(*told))
    ]


def _answers(db, since: datetime) -> list[dict[str, Any]]:
    """Answers to scheduled questions, where their owner wants them told. The question itself stays inside."""
    told = (AgentTask.tell, AgentTask.enabled, AgentTask.last_run_at >= since, AgentTask.conversation_id.is_not(None))
    return [
        {
            "key": f"answer:{t.id}:{int(t.last_run_at.timestamp())}",
            "event": "answer",
            "title": "A scheduled question could not be answered"
            if t.last_error
            else "A scheduled question has an answer",
            "text": "Only the person who asked can read it, on the page of the assistant.",
            "path": f"/assistant?conversation={quote(t.conversation_id)}",
            "at": t.last_run_at,
        }
        for t in db.scalars(select(AgentTask).where(*told))
    ]


def collect(now: datetime | None = None) -> int:
    """Write down what each destination is to be told and was not told yet."""
    now, new = now or utcnow(), 0
    with session_scope() as db:
        targets = db.scalars(select(NotifyTarget).where(NotifyTarget.enabled)).all()
        if not targets:
            return 0
        news = [n for find in (_failed_runs, _reached_alerts, _answers) for n in find(db, now - RECENT)]
        for t in targets:
            mine = [n for n in news if n["event"] in t.events and _utc(n["at"]) >= _utc(t.since)]
            keys = [n["key"] for n in mine]
            known = set(
                db.scalars(
                    select(NotifyMessage.key).where(NotifyMessage.target_id == t.id, NotifyMessage.key.in_(keys))
                )
            )
            for n in mine:
                if n["key"] not in known:
                    known.add(n["key"])
                    db.add(NotifyMessage(target_id=t.id, next_try_at=now, **n))
                    new += 1
        db.execute(delete(NotifyMessage).where(NotifyMessage.created_at < now - KEEP))
        db.commit()
    return new


def _utc(t: datetime) -> datetime:
    return t if t.tzinfo else t.replace(tzinfo=utcnow().tzinfo)  # SQLite forgets the time zone


def deliver(message_id: str, now: datetime | None = None) -> None:
    now = now or utcnow()
    with session_scope() as db:
        row = db.get(NotifyMessage, message_id)
        t = db.get(NotifyTarget, row.target_id) if row else None
        if row is None or t is None or not t.enabled or row.state != "pending":
            return
        target_id, sealed, name = t.id, t.address_encrypted, t.name
        m = Message(row.id, row.event, row.title, row.text, row.path, _utc(row.at), t.origin)
    error = None
    try:
        send(sealed, m)
    except SendError as e:
        error = str(e)
    with session_scope() as db:
        row, t = db.get(NotifyMessage, message_id), db.get(NotifyTarget, target_id)
        if row is None or t is None:
            return
        row.attempts += 1
        t.last_error = error
        if error is None:
            row.state, row.next_try_at, t.last_sent_at = "sent", None, now
        elif row.attempts > len(RETRY):
            row.state, row.next_try_at = "failed", None
        else:
            row.next_try_at = now + RETRY[row.attempts - 1]
        state = row.state
        db.commit()
    if state != "pending":
        audit("notify.send", "allowed" if state == "sent" else "failed", "scheduler", name, error or m.event)


def _run(message_id: str) -> None:
    try:
        deliver(message_id)
    except Exception:  # noqa: BLE001 - one message must not stop the others
        log.exception("could not send message %s", message_id)
    finally:
        with _lock:
            _inflight.discard(message_id)


def tell(now: datetime | None = None) -> list[str]:
    """Called by the scheduler tick: write down what is new, and hand what is due to the worker threads."""
    now = now or utcnow()
    collect(now)
    with session_scope() as db:
        due = db.scalars(
            select(NotifyMessage.id)
            .join(NotifyTarget, NotifyTarget.id == NotifyMessage.target_id)
            .where(NotifyTarget.enabled, NotifyMessage.state == "pending", NotifyMessage.next_try_at <= now)
            .order_by(NotifyMessage.created_at)
            .limit(50)
        ).all()
    queued = []
    for i in due:
        with _lock:
            if i in _inflight:
                continue
            _inflight.add(i)
        queued.append(i)
        _pool.submit(_run, i)
    return queued
