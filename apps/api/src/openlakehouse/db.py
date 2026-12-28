"""Control-plane metadata database (PostgreSQL) — ORM models and session handling."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, relationship, sessionmaker

from .config import get_settings


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    return uuid.uuid4().hex


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    password_hash: Mapped[str] = mapped_column(String(256))
    role: Mapped[str] = mapped_column(String(16))
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Single sign-on (ADR-0032): "local" (password) or "oidc"; external_id is "<issuer>|<sub>" for SSO users.
    auth_source: Mapped[str] = mapped_column(String(16), default="local", server_default="local")
    external_id: Mapped[str | None] = mapped_column(String(256), nullable=True, unique=True, index=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # SCIM (ADR-0039): the identity provider's id for this user; set only for SCIM-provisioned accounts.
    scim_external_id: Mapped[str | None] = mapped_column(String(256), nullable=True, index=True)
    # SCIM `active` as last pushed by the provider (None: not a SCIM account). The account is enabled only when
    # active and one of its groups (or OLH_OIDC_DEFAULT_ROLE) grants a role.
    scim_active: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # Single logout (ADR-0039): every sign-out everywhere bumps the epoch; tokens of an older epoch are refused.
    session_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    sessions_revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ScimGroup(Base):
    """A group pushed by the identity provider over SCIM (ADR-0039); its display name maps to a role through
    OLH_OIDC_ROLE_MAP, the same mapping single sign-on uses."""

    __tablename__ = "scim_groups"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    display_name: Mapped[str] = mapped_column(String(256), unique=True)
    external_id: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ScimGroupMember(Base):
    __tablename__ = "scim_group_members"
    group_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("scim_groups.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[str] = mapped_column(String(32), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    template: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class CatalogPrincipal(Base):
    """The Polaris principal of one user or service account (ADR-0035); its secret is Fernet-encrypted."""

    __tablename__ = "catalog_principals"
    owner_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    owner_name: Mapped[str] = mapped_column(String(128))
    principal: Mapped[str] = mapped_column(String(64), unique=True)
    client_id: Mapped[str] = mapped_column(String(128))
    secret_encrypted: Mapped[str] = mapped_column(Text)
    # Comma-separated Polaris principal roles currently assigned (olh_readers[,olh_writers][,olh_schema_<name>...]).
    roles: Mapped[str] = mapped_column(Text, default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ServiceCredential(Base):
    """Encrypted credentials the control plane uses (e.g. Polaris principals)."""

    __tablename__ = "service_credentials"
    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(128))
    secret_encrypted: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    pipeline: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    triggered_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Orchestration (M2): how the run was triggered and its place in a retry chain/backfill.
    trigger: Mapped[str] = mapped_column(String(16), default="manual", server_default="manual")
    attempt: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    max_retries: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    retry_delay_s: Mapped[int] = mapped_column(Integer, default=60, server_default="60")
    retry_of: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    not_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    schedule_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    backfill_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    backfill_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Execution backend (ADR-0017): "inprocess" or "dagster"; the Dagster run id once launched/claimed.
    executor: Mapped[str | None] = mapped_column(String(16), nullable=True)
    external_run_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    # Catalog environment the run reads and writes (ADR-0034): "prod" or a configured extra environment.
    environment: Mapped[str] = mapped_column(String(16), default="prod", server_default="prod")
    steps: Mapped[list[RunStep]] = relationship(
        back_populates="run", order_by="RunStep.position", cascade="all, delete-orphan"
    )


class RunStep(Base):
    __tablename__ = "pipeline_run_steps"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(16), default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rows_in: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    rows_out: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    snapshot_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    run: Mapped[PipelineRun] = relationship(back_populates="steps")


class RunLog(Base):
    __tablename__ = "pipeline_run_logs"
    seq: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    level: Mapped[str] = mapped_column(String(8), default="INFO")
    step: Mapped[str | None] = mapped_column(String(128), nullable=True)
    message: Mapped[str] = mapped_column(Text)


class QualityResult(Base):
    __tablename__ = "quality_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str | None] = mapped_column(String(32), index=True, nullable=True)
    table_ident: Mapped[str] = mapped_column(String(256), index=True)
    check: Mapped[str] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(16))
    observed: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LineageEdge(Base):
    __tablename__ = "lineage_edges"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source: Mapped[str] = mapped_column(String(256), index=True)
    target: Mapped[str] = mapped_column(String(256), index=True)
    pipeline: Mapped[str] = mapped_column(String(128))
    step: Mapped[str] = mapped_column(String(128))
    run_id: Mapped[str] = mapped_column(String(32))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OpenLineageEvent(Base):
    """Raw OpenLineage RunEvents emitted by pipelines (for export to Marquez/OpenMetadata)."""

    __tablename__ = "openlineage_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String(64), index=True)
    event_type: Mapped[str] = mapped_column(String(16))
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class QueryHistory(Base):
    __tablename__ = "query_history"
    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=new_id)
    sql: Mapped[str] = mapped_column(Text)
    engine: Mapped[str] = mapped_column(String(16), default="duckdb")
    status: Mapped[str] = mapped_column(String(16), default="running")
    elapsed_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    row_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    username: Mapped[str] = mapped_column(String(64), index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class SavedQuery(Base):
    __tablename__ = "saved_queries"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    sql: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The question it answers, once an engineer confirmed that it does (ADR-0113).
    question: Mapped[str | None] = mapped_column(Text, nullable=True)
    checked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentConversation(Base):
    """A saved workspace-agent conversation (ADR-0047). Private to its owner."""

    __tablename__ = "agent_conversations"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(32), index=True)  # a user or a service account
    title: Mapped[str] = mapped_column(String(200))
    messages: Mapped[list[Any]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class OAuthClient(Base):
    """An MCP client registered through OAuth Dynamic Client Registration (ADR-0051; public clients only).
    Clients that use a Client ID Metadata Document are not stored: their HTTPS URL is the client id."""

    __tablename__ = "oauth_clients"
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_name: Mapped[str] = mapped_column(String(100))
    redirect_uris: Mapped[list[Any]] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class OAuthCode(Base):
    """A single-use authorization code (ADR-0051). Only the SHA-256 of the code is stored."""

    __tablename__ = "oauth_codes"
    code_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(512))
    client_name: Mapped[str] = mapped_column(String(100))
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    redirect_uri: Mapped[str] = mapped_column(String(2048))
    code_challenge: Mapped[str] = mapped_column(String(128))
    scope: Mapped[str] = mapped_column(String(200))
    resource: Mapped[str] = mapped_column(String(512))
    epoch: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    grant_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class OAuthGrant(Base):
    """A user's consent for one MCP client (ADR-0051): holds the rotating refresh token (hashes only) and is what
    "Connected apps" lists and revokes. Access tokens name their grant, so revoking it ends them at once."""

    __tablename__ = "oauth_grants"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    client_id: Mapped[str] = mapped_column(String(512))
    client_name: Mapped[str] = mapped_column(String(100))
    scope: Mapped[str] = mapped_column(String(200))
    resource: Mapped[str] = mapped_column(String(512))
    epoch: Mapped[int] = mapped_column(Integer, default=0)
    refresh_hash: Mapped[str] = mapped_column(String(64))
    previous_refresh_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ActionRequest(Base):
    """A change an external agent asked for through an MCP write tool (ADR-0052). Nothing happens until the person
    who connected the agent approves it in the workspace; approval runs it as that person."""

    __tablename__ = "action_requests"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    requester_id: Mapped[str] = mapped_column(String(32), index=True)
    requester: Mapped[str] = mapped_column(String(64))
    client: Mapped[str] = mapped_column(String(200))  # the connected app's name, or "workspace session"
    kind: Mapped[str] = mapped_column(String(32))  # one of actions.KINDS
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    grant_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # the app connection (ADR-0056)
    reason: Mapped[str] = mapped_column(String(1000), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)


class ActionRule(Base):
    """An "always allow" rule (ADR-0056): requests from one app connection (OAuth grant) that match it exactly are
    approved at once, as the person, up to a rate limit. Only pipeline runs with fixed parameters qualify."""

    __tablename__ = "action_rules"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    grant_id: Mapped[str] = mapped_column(String(32), index=True)
    client: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(32))
    match: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    window_uses: Mapped[int] = mapped_column(Integer, default=0)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class AgentMemory(Base):
    """A note the user saved for the workspace agent (ADR-0057): a lasting preference or fact, confirmed by the
    user, added to the agent's instructions in every later conversation."""

    __tablename__ = "agent_memories"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    note: Mapped[str] = mapped_column(String(300))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MetricAlert(Base):
    """A limit on a metric that is checked on a cron schedule, as its owner (ADR-0097). Private to its owner."""

    __tablename__ = "metric_alerts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(32), index=True)
    metric: Mapped[str] = mapped_column(String(63))  # by name: a deleted metric can come back
    measure: Mapped[str] = mapped_column(String(16), default="value")
    period: Mapped[str | None] = mapped_column(String(16), nullable=True)
    op: Mapped[str] = mapped_column(String(8))
    threshold: Mapped[float] = mapped_column(Float)
    filters: Mapped[list[Any]] = mapped_column(JSON, default=list)
    cron: Mapped[str] = mapped_column(String(128))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_check_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    state: Mapped[str | None] = mapped_column(String(16), nullable=True)  # ok | alert | no_data | error
    state_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    compared: Mapped[float | None] = mapped_column(Float, nullable=True)  # what the limit was compared with
    usual: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # low, high, periods (ADR-0107)
    why: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # the groups that changed (ADR-0105)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    tell: Mapped[bool] = mapped_column(Boolean, default=False)  # also outside the platform (ADR-0202)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NotifyTarget(Base):
    """Where people are told about failed runs and alerts outside the platform (ADR-0202). Admins only."""

    __tablename__ = "notify_targets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(64), unique=True)
    kind: Mapped[str] = mapped_column(String(16))  # webhook | slack | ntfy | email
    address_encrypted: Mapped[str] = mapped_column(Text)  # URL, mail server and secret; never returned
    shown: Mapped[str] = mapped_column(String(300))  # the part of the address people may see
    origin: Mapped[str] = mapped_column(String(300), default="")
    events: Mapped[list[str]] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)  # what is older is not told
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class NotifyMessage(Base):
    """One message to one destination, kept until it arrived or was given up. ``key`` says what it is about."""

    __tablename__ = "notify_messages"
    __table_args__ = (UniqueConstraint("target_id", "key", name="uq_notify_messages_target_key"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    target_id: Mapped[str] = mapped_column(String(32))
    key: Mapped[str] = mapped_column(String(128))
    event: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(300))
    text: Mapped[str] = mapped_column(Text)
    path: Mapped[str] = mapped_column(String(300))
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    state: Mapped[str] = mapped_column(String(16), default="pending")  # pending | sent | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_try_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AgentTask(Base):
    """A question the workspace agent answers on a cron schedule, as its owner (ADR-0069). Private to its owner."""

    __tablename__ = "agent_tasks"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    owner_id: Mapped[str] = mapped_column(String(32), index=True)
    question: Mapped[str] = mapped_column(String(2000))
    cron: Mapped[str] = mapped_column(String(128))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    next_run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    conversation_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    tell: Mapped[bool] = mapped_column(Boolean, default=False)  # also outside the platform (ADR-0202)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class RunExplanation(Base):
    """Why a run failed, as the assistant found out without being asked (ADR-0071). ``same_as`` names the run whose
    explanation was reused because the same pipeline failed with the same error."""

    __tablename__ = "run_explanations"
    run_id: Mapped[str] = mapped_column(ForeignKey("pipeline_runs.id", ondelete="CASCADE"), primary_key=True)
    text: Mapped[str | None] = mapped_column(Text, nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    same_as: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    username: Mapped[str | None] = mapped_column(String(64), nullable=True)
    action: Mapped[str] = mapped_column(String(64))
    resource: Mapped[str] = mapped_column(String(512), default="")
    outcome: Mapped[str] = mapped_column(String(16))
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)


class ServiceAccount(Base):
    """A named non-person principal that owns API tokens (M6, ADR-0024)."""

    __tablename__ = "service_accounts"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    disabled: Mapped[bool] = mapped_column(Boolean, default=False)


class ApiToken(Base):
    """An API token. Only a salted SHA-256 of the secret is stored (ADR-0024); the token itself is shown once."""

    __tablename__ = "api_tokens"
    id: Mapped[str] = mapped_column(String(16), primary_key=True)  # public lookup id, not secret
    service_account_id: Mapped[str] = mapped_column(ForeignKey("service_accounts.id"), index=True)
    owner_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)  # the creator
    name: Mapped[str] = mapped_column(String(128))
    role: Mapped[str] = mapped_column(String(16))
    salt: Mapped[str] = mapped_column(String(64))
    secret_hash: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


@lru_cache
def get_engine() -> Engine:
    return create_engine(get_settings().database_url, pool_pre_ping=True, pool_size=10, max_overflow=10)


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


def session_scope() -> Session:
    return _session_factory()()


def get_db() -> Iterator[Session]:
    db = session_scope()
    try:
        yield db
    finally:
        db.close()


class Schedule(Base):
    """A cron schedule that submits pipeline runs (lite-profile scheduler)."""

    __tablename__ = "pipeline_schedules"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128), unique=True)
    pipeline: Mapped[str] = mapped_column(String(128), index=True)
    cron: Mapped[str] = mapped_column(String(128))
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    max_retries: Mapped[int] = mapped_column(Integer, default=0)
    retry_delay_s: Mapped[int] = mapped_column(Integer, default=60)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_fired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Table-change triggers (ADR-0027): "cron" fires on ``cron``; "table" fires when a watched table gets a new
    # snapshot. ``watch_state`` holds the last snapshot id seen per table ("" = table missing).
    trigger_type: Mapped[str] = mapped_column(String(16), default="cron", server_default="cron")
    watch_tables: Mapped[list[str] | None] = mapped_column(JSON, nullable=True)
    watch_state: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    # File-arrival triggers (ADR-0031): trigger_type "file" fires once per new file matching ``watch_path``
    # (landing/<folder>/<glob>); ``watch_state`` then holds {"seen": [...], "pending": [...]}.
    watch_path: Mapped[str | None] = mapped_column(String(256), nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Catalog environment its runs use, and where watched tables are read (ADR-0034).
    environment: Mapped[str] = mapped_column(String(16), default="prod", server_default="prod")


class Backfill(Base):
    """Runs a pipeline over consecutive date windows, one window at a time."""

    __tablename__ = "pipeline_backfills"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    pipeline: Mapped[str] = mapped_column(String(128), index=True)
    status: Mapped[str] = mapped_column(String(16), default="running", index=True)
    start_param: Mapped[str] = mapped_column(String(64))
    end_param: Mapped[str] = mapped_column(String(64))
    windows: Mapped[list[Any]] = mapped_column(JSON, default=list)  # [[start, end], ...]
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    max_retries: Mapped[int] = mapped_column(Integer, default=0)
    retry_delay_s: Mapped[int] = mapped_column(Integer, default=60)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    environment: Mapped[str] = mapped_column(String(16), default="prod", server_default="prod")
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Connection(Base):
    """A registered external data source for ingestion connectors (ADR-0016).

    ``config`` holds non-secret settings only (host, port, database, base URL, ...). The secret
    (password, token, secret key) is Fernet-encrypted like :class:`ServiceCredential` and is never
    returned by the API.
    """

    __tablename__ = "connections"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    kind: Mapped[str] = mapped_column(String(16))
    description: Mapped[str] = mapped_column(Text, default="")
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Dashboard(Base):
    """A grid of chart widgets over SQL (ADR-0020). Results are computed with the refreshing user's role."""

    __tablename__ = "dashboards"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(128))
    project: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    layout: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    parameters: Mapped[list[Any]] = mapped_column(JSON, default=list)
    template: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cache_ttl_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    refresh_cron: Mapped[str | None] = mapped_column(String(128), nullable=True)
    refresh_timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    next_refresh_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, index=True)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_refresh_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    widgets: Mapped[list[DashboardWidget]] = relationship(
        back_populates="dashboard", order_by="DashboardWidget.position_index", cascade="all, delete-orphan"
    )


class DashboardWidget(Base):
    __tablename__ = "dashboard_widgets"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    dashboard_id: Mapped[str] = mapped_column(ForeignKey("dashboards.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(128))
    saved_query_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    sql: Mapped[str | None] = mapped_column(Text, nullable=True)
    metric: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)  # ADR-0096
    engine: Mapped[str] = mapped_column(String(16), default="duckdb")
    chart: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    position: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    position_index: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    dashboard: Mapped[Dashboard] = relationship(back_populates="widgets")


class DashboardResult(Base):
    """Cached result of one widget for one set of parameter values (expires after the dashboard's TTL)."""

    __tablename__ = "dashboard_results"
    __table_args__ = (UniqueConstraint("widget_id", "params_key", name="uq_dashboard_results_widget_params"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    widget_id: Mapped[str] = mapped_column(ForeignKey("dashboard_widgets.id", ondelete="CASCADE"), index=True)
    params_key: Mapped[str] = mapped_column(String(64))
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    columns: Mapped[list[Any]] = mapped_column(JSON, default=list)
    rows: Mapped[list[Any]] = mapped_column(JSON, default=list)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    elapsed_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    refreshed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    refreshed_by: Mapped[str] = mapped_column(String(64))
    refreshed_role: Mapped[str] = mapped_column(String(16))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MaintenanceRecord(Base):
    """One table-maintenance operation (or dry run) on one Iceberg table (ADR-0021)."""

    __tablename__ = "table_maintenance_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    table_ident: Mapped[str] = mapped_column(String(256), index=True)
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    operation: Mapped[str] = mapped_column(String(32))
    dry_run: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16))
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class FeatureView(Base):
    """Named, reusable features of one Iceberg table: entity key, event time and feature columns (ADR-0033)."""

    __tablename__ = "feature_views"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(48), unique=True, index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    source_table: Mapped[str] = mapped_column(String(256))
    entity_column: Mapped[str] = mapped_column(String(128))
    time_column: Mapped[str] = mapped_column(String(128))
    features: Mapped[list[str]] = mapped_column(JSON, default=list)
    availability_lag_s: Mapped[int] = mapped_column(Integer, default=0)
    ttl_s: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The newest values of each entity are in ``online_features`` as of then (ADR-0258). Empty: not online.
    online_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    online_entities: Mapped[int | None] = mapped_column(Integer, nullable=True)
    online_snapshot_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)


class OnlineFeature(Base):
    """The newest values of one entity of a feature view, for models that answer at once (ADR-0258)."""

    __tablename__ = "online_features"
    view_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("feature_views.id", ondelete="CASCADE"), primary_key=True
    )
    entity: Mapped[str] = mapped_column(String(256), primary_key=True)
    event_time: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    values: Mapped[dict[str, Any]] = mapped_column(JSON)


class SqlModel(Base):
    """A SQL model of a workspace project, materialized as an Iceberg table by ``sql_models`` (ADR-0026)."""

    __tablename__ = "sql_models"
    __table_args__ = (UniqueConstraint("project_id", "name", name="uq_sql_models_project_name"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    project_id: Mapped[str] = mapped_column(String(32), ForeignKey("projects.id"), index=True)
    name: Mapped[str] = mapped_column(String(63))
    namespace: Mapped[str] = mapped_column(String(63))
    sql: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text, default="")
    tests: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    materialization: Mapped[str] = mapped_column(String(16), default="table")
    unique_key: Mapped[list[str]] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MetricDef(Base):
    """A metric that is defined once and asked for by name (ADR-0096)."""

    __tablename__ = "metric_defs"
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(63), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    table_name: Mapped[str] = mapped_column(String(130))
    expression: Mapped[str] = mapped_column(Text)
    filter: Mapped[str] = mapped_column(Text, default="")
    time_column: Mapped[str | None] = mapped_column(String(255), nullable=True)
    dimensions: Mapped[list[str]] = mapped_column(JSON, default=list)
    # Tables with one row per key, whose columns the metric may also be split by (ADR-0103): [{table, on, key, columns}]
    lookups: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, server_default="[]")
    unit: Mapped[str] = mapped_column(String(32), default="")
    # What it should reach in each period (ADR-0111): {period, direction, value}
    goal: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True), nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class RestrictedSchema(Base):
    """A schema whose tables only engineers and admins can read (ADR-0086), in every environment."""

    __tablename__ = "restricted_schemas"
    name: Mapped[str] = mapped_column(String(63), primary_key=True)
    reason: Mapped[str] = mapped_column(String(300), default="")
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SchemaShare(Base):
    """A person who may read a restricted schema although their role may not (ADR-0110)."""

    __tablename__ = "schema_shares"
    schema: Mapped[str] = mapped_column(ForeignKey("restricted_schemas.name", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class SchemaGroupShare(Base):
    """A provisioned group whose members may read a restricted schema (ADR-0114)."""

    __tablename__ = "schema_group_shares"
    schema: Mapped[str] = mapped_column(ForeignKey("restricted_schemas.name", ondelete="CASCADE"), primary_key=True)
    group_id: Mapped[str] = mapped_column(
        ForeignKey("scim_groups.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TextVector(Base):
    """What an embedding model made of the description of a table (ADR-0218), so that a restart does not forget it.
    ``key`` is a hash of the model and the text; the text itself is not here."""

    __tablename__ = "text_vectors"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    vector: Mapped[bytes] = mapped_column(LargeBinary)  # 32-bit floats, little-endian
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class AssetVersion(Base):
    """What a SQL model, dashboard or notebook was before a change replaced it (ADR-0084, ADR-0088). ``asset`` is
    ``project_id/name`` for a model or notebook and the id of a dashboard, so that they survive
    being deleted and restored."""

    __tablename__ = "asset_versions"
    __table_args__ = (Index("ix_asset_versions_asset", "kind", "asset", "changed_at"),)
    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(16))  # model | dashboard | notebook | metric
    asset: Mapped[str] = mapped_column(String(128))
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    written_by: Mapped[str] = mapped_column(String(64))
    written_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    action: Mapped[str] = mapped_column(String(16))  # what replaced it: update | delete | restore | edit
    changed_by: Mapped[str] = mapped_column(String(64))
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
