"""Connections registry for ingestion connectors (ADR-0016).

A connection is a named external source (``postgres``, ``mysql``, ``http`` or ``s3``). Its ``config``
holds non-secret settings and is validated per kind here; the single secret (database password, API
token, S3 secret key) is stored Fernet-encrypted with the same key as the platform's service
credentials and is never returned by the API, written to run parameters, logs, errors or the audit log.

Pipelines reference connections by *name* (``params={"connection": "crm"}``) and resolve them at run
time with :func:`resolve`, so rotating a secret never requires touching schedules.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import quote, quote_plus, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy import select

from .db import Connection, session_scope
from .security import decrypt_secret

KINDS = ("postgres", "mysql", "http", "s3")
NAME_RE = re.compile(r"^[a-z][a-z0-9_\-]{0,63}$")
TIMEOUT_S = 10

# Header names that carry credentials: they belong in the encrypted secret, never in config.
_SENSITIVE_HEADER = re.compile(r"(auth|token|secret|password|passwd|cookie|api[-_]?key|session|signature)", re.I)
_HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.\-]{0,251}[A-Za-z0-9])?$")


class ConnectionConfigError(ValueError):
    """Invalid connection definition or reference (message is safe to show)."""


def _url_ok(url: str, field_name: str) -> str:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"{field_name} must be an http(s) URL")
    if parts.username or parts.password or "@" in parts.netloc:
        raise ValueError(f"{field_name} must not contain credentials; put them in the connection secret")
    return url.rstrip("/")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SqlConfig(_Strict):
    host: str = Field(min_length=1, max_length=253)
    port: int | None = Field(None, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    sslmode: Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"] | None = None

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not _HOST_RE.fullmatch(v):
            raise ValueError("host must be a hostname or IP address")
        return v


class HttpAuth(_Strict):
    type: Literal["none", "bearer", "api_key", "basic"] = "none"
    name: str | None = Field(None, max_length=128, description="api_key: header or query parameter name")
    location: Literal["header", "query"] = "header"
    username: str | None = Field(None, max_length=128, description="basic: user name")

    @model_validator(mode="after")
    def _check(self) -> HttpAuth:
        if self.type == "api_key" and not self.name:
            raise ValueError("auth.name is required for api_key auth")
        if self.type == "basic" and not self.username:
            raise ValueError("auth.username is required for basic auth")
        return self


class HttpConfig(_Strict):
    base_url: str = Field(min_length=8, max_length=2048)
    headers: dict[str, str] = Field(default_factory=dict)
    auth: HttpAuth = Field(default_factory=HttpAuth)
    test_path: str = Field("", max_length=1024, description="Path requested by the connection test")

    @field_validator("base_url")
    @classmethod
    def _base(cls, v: str) -> str:
        return _url_ok(v, "base_url")

    @field_validator("headers")
    @classmethod
    def _headers(cls, v: dict[str, str]) -> dict[str, str]:
        for k in v:
            if not re.fullmatch(r"[A-Za-z0-9\-]{1,64}", k):
                raise ValueError(f"invalid header name {k!r}")
            if _SENSITIVE_HEADER.search(k):
                raise ValueError(f"header {k!r} looks like a credential; use auth + the connection secret instead")
        return v


class S3Config(_Strict):
    bucket: str = Field(min_length=3, max_length=63, pattern=r"^[a-z0-9][a-z0-9.\-]+$")
    access_key_id: str = Field(min_length=1, max_length=128)
    endpoint_url: str | None = Field(None, max_length=2048, description="Omit for AWS S3")
    region: str = Field("us-east-1", max_length=64)
    path_style: bool = True

    @field_validator("endpoint_url")
    @classmethod
    def _ep(cls, v: str | None) -> str | None:
        return None if v is None else _url_ok(v, "endpoint_url")


CONFIG_MODELS: dict[str, type[_Strict]] = {
    "postgres": SqlConfig,
    "mysql": SqlConfig,
    "http": HttpConfig,
    "s3": S3Config,
}


def secret_required(kind: str, config: dict[str, Any]) -> bool:
    if kind == "http":
        return config.get("auth", {}).get("type", "none") != "none"
    return True


def validate_config(kind: str, config: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalise a connection config. Raises ``ConnectionConfigError`` with a safe message."""
    if kind not in CONFIG_MODELS:
        raise ConnectionConfigError(f"kind must be one of {list(KINDS)}")
    try:
        model = CONFIG_MODELS[kind].model_validate(config)
    except ValidationError as e:
        msgs = "; ".join(f"{'.'.join(str(x) for x in err['loc']) or 'config'}: {err['msg']}" for err in e.errors())
        raise ConnectionConfigError(f"invalid {kind} config: {msgs}") from None
    return model.model_dump(exclude_none=True)


# ------------------------------------------------------------------------------------ redaction
_URL_USERINFO = re.compile(r"(?P<scheme>[a-zA-Z][a-zA-Z0-9+.\-]*://)(?P<user>[^:/@\s]*):(?P<pw>[^@/\s]+)@")


def redact(text: str, secrets: list[str | None] | tuple[str | None, ...] = ()) -> str:
    """Remove secrets from a message: every known secret (also URL-encoded) and URL userinfo passwords."""
    out = _URL_USERINFO.sub(lambda m: f"{m['scheme']}{m['user']}:***@", str(text))
    for s in secrets:
        if not s or len(s) < 4:
            continue
        for form in {s, quote(s, safe=""), quote_plus(s)}:
            out = out.replace(form, "***")
    return out


# ------------------------------------------------------------------------------------ resolution
@dataclass(frozen=True)
class ResolvedConnection:
    name: str
    kind: str
    config: dict[str, Any]
    secret: str | None = field(default=None, repr=False)

    def redact(self, text: str) -> str:
        return redact(text, [self.secret])

    # -- SQL
    def sqlalchemy_url(self) -> Any:
        from sqlalchemy import URL

        if self.kind not in ("postgres", "mysql"):
            raise ConnectionConfigError(f"connection {self.name!r} is a {self.kind} connection, not a database")
        c = self.config
        driver = "postgresql+psycopg" if self.kind == "postgres" else "mysql+pymysql"
        query = {"sslmode": c["sslmode"]} if c.get("sslmode") else {}
        return URL.create(
            driver,
            username=c["username"],
            password=self.secret,
            host=c["host"],
            port=c.get("port") or (5432 if self.kind == "postgres" else 3306),
            database=c["database"],
            query=query,
        )

    def connect_args(self) -> dict[str, Any]:
        return {"connect_timeout": TIMEOUT_S}

    # -- HTTP
    def http_auth(self) -> tuple[dict[str, str], dict[str, str], tuple[str, str] | None]:
        """(headers, query params, basic auth) to authenticate requests; secrets included."""
        auth = self.config.get("auth", {}) if self.kind == "http" else {}
        kind, secret = auth.get("type", "none"), self.secret or ""
        if kind == "bearer":
            return {"Authorization": f"Bearer {secret}"}, {}, None
        if kind == "api_key":
            if auth.get("location", "header") == "query":
                return {}, {auth["name"]: secret}, None
            return {auth["name"]: secret}, {}, None
        if kind == "basic":
            return {}, {}, (auth["username"], secret)
        return {}, {}, None

    # -- S3
    def s3_filesystem(self) -> Any:
        from pyarrow import fs

        if self.kind != "s3":
            raise ConnectionConfigError(f"connection {self.name!r} is a {self.kind} connection, not s3")
        c = self.config
        kw: dict[str, Any] = {
            "access_key": c["access_key_id"],
            "secret_key": self.secret,
            "region": c.get("region", "us-east-1"),
            "connect_timeout": TIMEOUT_S,
            "request_timeout": 60,
        }
        if c.get("endpoint_url"):
            scheme, host = c["endpoint_url"].split("://", 1)
            kw.update(endpoint_override=host, scheme=scheme, force_virtual_addressing=not c.get("path_style", True))
        return fs.S3FileSystem(**kw)

    # -- lineage
    def public_uri(self, suffix: str = "") -> str:
        """A URI identifying the source without credentials (for lineage and logs)."""
        c = self.config
        if self.kind in ("postgres", "mysql"):
            port = c.get("port") or (5432 if self.kind == "postgres" else 3306)
            base = f"{self.kind}://{c['host']}:{port}/{c['database']}"
        elif self.kind == "http":
            p = urlsplit(c["base_url"])
            base = f"{p.scheme}://{p.netloc}{p.path}"
        else:
            base = f"s3://{c['bucket']}"
        return f"{base}/{suffix.lstrip('/')}" if suffix else base


def resolve(name: str) -> ResolvedConnection:
    """Load a connection by name and decrypt its secret (for use inside pipeline runs only)."""
    with session_scope() as db:
        row = db.scalar(select(Connection).where(Connection.name == name))
        if row is None:
            raise ConnectionConfigError(f"Unknown connection {name!r}")
        secret = decrypt_secret(row.secret_encrypted) if row.secret_encrypted else None
        return ResolvedConnection(row.name, row.kind, dict(row.config), secret)


def from_row(row: Connection) -> ResolvedConnection:
    secret = decrypt_secret(row.secret_encrypted) if row.secret_encrypted else None
    return ResolvedConnection(row.name, row.kind, dict(row.config), secret)


# ------------------------------------------------------------------------------------ testing
def _test_sql(conn: ResolvedConnection) -> str:
    import sqlalchemy as sa

    eng = sa.create_engine(conn.sqlalchemy_url(), connect_args=conn.connect_args(), poolclass=sa.pool.NullPool)
    try:
        with eng.connect() as c:
            version = c.execute(sa.text("SELECT version()")).scalar()
        return f"connected; server {str(version)[:120]}"
    finally:
        eng.dispose()


def _test_http(conn: ResolvedConnection) -> str:
    import httpx

    headers, params, basic = conn.http_auth()
    url = conn.config["base_url"] + "/" + conn.config.get("test_path", "").lstrip("/")
    r = httpx.get(
        url,
        headers={**conn.config.get("headers", {}), **headers},
        params=params,
        auth=basic,
        timeout=TIMEOUT_S,
        follow_redirects=False,
    )
    if r.status_code >= 400:
        raise RuntimeError(f"HTTP {r.status_code} from {conn.public_uri(conn.config.get('test_path', ''))}")
    return f"HTTP {r.status_code}"


def _test_s3(conn: ResolvedConnection) -> str:
    from pyarrow import fs

    info = conn.s3_filesystem().get_file_info(conn.config["bucket"])
    if info.type == fs.FileType.NotFound:
        raise RuntimeError(f"bucket {conn.config['bucket']!r} not found or not accessible")
    return f"bucket {conn.config['bucket']} reachable"


def test_connection(conn: ResolvedConnection) -> dict[str, Any]:
    """Real connectivity check. Never raises; the message is redacted."""
    t0 = time.monotonic()
    try:
        fn = {"postgres": _test_sql, "mysql": _test_sql, "http": _test_http, "s3": _test_s3}[conn.kind]
        message, ok = fn(conn), True
    except Exception as e:  # noqa: BLE001 — any failure is reported back, redacted
        message, ok = f"{type(e).__name__}: {e}", False
    return {"ok": ok, "message": conn.redact(message)[:2000], "elapsed_ms": int((time.monotonic() - t0) * 1000)}
