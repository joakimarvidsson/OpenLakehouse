"""Per-user Polaris principals (ADR-0035).

Every platform user and service account that touches the catalog interactively (Data Explorer, SQL editor, MCP,
feature lookups) gets its own Polaris principal ``olh_u_<id>``. It is a member of the principal role
``olh_readers``, and of ``olh_writers`` when its platform role is engineer or admin. A catalog session always asks
Polaris for exactly one of those roles (OAuth scope ``PRINCIPAL_ROLE:<role>``), chosen from the caller's
*effective* role (an analyst-scoped API token of an engineer reads only), so Polaris sees, logs and authorizes the
actual caller instead of a shared service principal.

Principals are created on first use. Their secrets are stored Fernet-encrypted in ``catalog_principals`` and
never leave the control plane. Lowering a user's role revokes ``olh_writers``; disabling a user or service
account deletes its principal (a later re-enable creates a fresh one). Pipelines keep the service principals.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import CatalogPrincipal, SchemaGroupShare, SchemaShare, ScimGroupMember, session_scope, utcnow
from ..security import ROLE_RANK, Principal, decrypt_secret, encrypt_secret
from .polaris import READERS_ROLE, WRITERS_ROLE, ClientCredential, PolarisAdmin, share_role

log = logging.getLogger(__name__)

Access = Literal["read", "write"]

_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
# Callbacks that drop cached catalog clients / DuckDB engines of an owner (registered by catalog.py and query.py).
_forget_hooks: list[Callable[[str], None]] = []


@dataclass(frozen=True)
class OwnerCredential:
    owner_id: str
    principal: str
    credential: ClientCredential
    scope: str


def principal_name(owner_id: str) -> str:
    return f"olh_u_{owner_id}"


def wanted_roles(role: str) -> list[str]:
    """Polaris principal roles for a platform role: everyone reads, engineers and admins also write."""
    return [READERS_ROLE, WRITERS_ROLE] if ROLE_RANK[role] >= ROLE_RANK["engineer"] else [READERS_ROLE]


def shared_roles(db: Session, owner_id: str) -> list[str]:
    """The Polaris roles of the restricted schemas that were shared with this person (ADR-0110) or with a group
    that they are in now (ADR-0114)."""
    own = select(SchemaShare.schema).where(SchemaShare.user_id == owner_id)
    by_group = (
        select(SchemaGroupShare.schema)
        .join(ScimGroupMember, ScimGroupMember.group_id == SchemaGroupShare.group_id)
        .where(ScimGroupMember.user_id == owner_id)
    )
    return [share_role(ns) for ns in sorted({*db.scalars(own), *db.scalars(by_group)})]


def scope_for(access: Access, shared: Sequence[str] = ()) -> str:
    roles = [WRITERS_ROLE] if access == "write" else [READERS_ROLE, *shared]
    return " ".join(f"PRINCIPAL_ROLE:{r}" for r in roles)


def on_forget(hook: Callable[[str], None]) -> None:
    _forget_hooks.append(hook)


def _lock(owner_id: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(owner_id, threading.Lock())


def _roles(row: CatalogPrincipal) -> list[str]:
    return [r for r in row.roles.split(",") if r]


def credential_for(p: Principal, access: Access, admin: PolarisAdmin | None = None) -> OwnerCredential:
    """The caller's own Polaris credential and the session scope for ``access`` (creating the principal and
    adding missing role memberships on first use)."""
    if access == "write" and not p.has_role("engineer"):
        raise PermissionError(f"{p.username} has no write access to the catalog")
    name = principal_name(p.id)
    with _lock(p.id), session_scope() as db:
        row = db.get(CatalogPrincipal, p.id)
        if row is None:
            admin = admin or PolarisAdmin()
            cred = admin.ensure_principal(name)
            if cred is None:  # principal exists in Polaris but its secret is not ours (e.g. restored database)
                cred = admin.rotate_principal(name)
            row = CatalogPrincipal(
                owner_id=p.id,
                owner_name=p.username[:128],
                principal=name,
                client_id=cred.client_id,
                secret_encrypted=encrypt_secret(cred.client_secret),
                roles="",
            )
            db.add(row)
            db.flush()
            log.info("created Polaris principal %s for %s", name, p.username)
        have = _roles(row)
        shared = shared_roles(db, p.id) if p.shares and access == "read" else []
        missing = [r for r in [*wanted_roles(p.role), *shared] if r not in have]
        if missing:
            admin = admin or PolarisAdmin()
            for r in missing:
                admin.assign_principal_role(name, r)
            row.roles = ",".join([*have, *missing])
        row.last_used_at = utcnow()
        db.commit()
        cred = ClientCredential(row.client_id, decrypt_secret(row.secret_encrypted))
    return OwnerCredential(owner_id=p.id, principal=name, credential=cred, scope=scope_for(access, shared))


def sync_role(owner_id: str, role: str, admin: PolarisAdmin | None = None) -> None:
    """After a role change, or when a schema is no longer shared: revoke principal roles that are not allowed any more
    (grants are added lazily on next use)."""
    with _lock(owner_id), session_scope() as db:
        row = db.get(CatalogPrincipal, owner_id)
        if row is None:
            return
        allowed = [*wanted_roles(role), *shared_roles(db, owner_id)]
        extra = [r for r in _roles(row) if r not in allowed]
        if not extra:
            return
        admin = admin or PolarisAdmin()
        for r in extra:
            admin.revoke_principal_role(row.principal, r)
        row.roles = ",".join(r for r in _roles(row) if r in allowed)
        db.commit()
        log.info("revoked %s from Polaris principal %s", ",".join(extra), row.principal)
    _forget(owner_id)


def role_deleted(role: str) -> None:
    """A role that is gone from Polaris is nobody's any more, so it is assigned again if it comes back."""
    with session_scope() as db:
        for row in db.scalars(select(CatalogPrincipal).where(CatalogPrincipal.roles.contains(role))):
            row.roles = ",".join(r for r in _roles(row) if r != role)
        db.commit()


def drop(owner_id: str, admin: PolarisAdmin | None = None) -> bool:
    """Delete the Polaris principal of a disabled user or service account. Returns whether one existed."""
    with _lock(owner_id), session_scope() as db:
        row = db.get(CatalogPrincipal, owner_id)
        if row is None:
            return False
        (admin or PolarisAdmin()).delete_principal(row.principal)
        db.delete(row)
        db.commit()
        log.info("deleted Polaris principal %s", row.principal)
    _forget(owner_id)
    return True


def _forget(owner_id: str) -> None:
    for hook in _forget_hooks:
        try:
            hook(owner_id)
        except Exception:  # noqa: BLE001 — cache cleanup must not break the admin request
            log.exception("failed to drop cached catalog sessions of %s", owner_id)


def access_changed(owner_id: str, username: str, role: str | None) -> None:
    """Apply a user/service-account change to its principal: ``role=None`` means disabled (delete the principal),
    otherwise revoke what the new role does not allow. A Polaris failure is logged and audited, never raised:
    catalog sessions are scoped to the caller's current role anyway, so a stale membership is never activated."""
    from ..security import audit

    try:
        if role is None:
            if drop(owner_id):
                audit("catalog.principal.delete", "allowed", None, principal_name(owner_id), username)
        else:
            sync_role(owner_id, role)
    except Exception as e:  # noqa: BLE001
        log.exception("could not update the Polaris principal of %s", username)
        audit("catalog.principal.sync", "failed", None, principal_name(owner_id), f"{username}: {e}"[:500])
    finally:
        _forget(owner_id)  # whatever Polaris said: the next session asks for the roles that hold now
