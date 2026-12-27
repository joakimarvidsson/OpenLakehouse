"""Restricted schemas (ADR-0086): only engineers and admins can read their tables.

Polaris only knows grants, not denials, and it applies them for every engine. So while no schema is restricted, the
readers' catalog role reads the whole catalog as before. As soon as one is, that role loses the privileges on the
catalog as a whole and gets them on each other schema instead. A schema that was created since the last ``sync`` can
not be read by readers yet, so a mistake here hides data rather than showing it.

A restriction holds in every environment, because tables are copied between them.

An admin can share a restricted schema with people (ADR-0110). It then has a role of its own, which reads that schema
and nothing else, and ``principals`` gives that role to their own Polaris principals. The same holds for the members of
a group that the identity provider keeps up to date (ADR-0114).
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from ..config import get_settings
from ..db import RestrictedSchema, SchemaGroupShare, SchemaShare, session_scope
from . import principals
from .polaris import READER_CATALOG_ROLE, READER_DATA_PRIVILEGES, SHARE_PREFIX, PolarisAdmin, share_role

log = logging.getLogger(__name__)

_lock = threading.Lock()


def names() -> set[str]:
    with session_scope() as db:
        return set(db.scalars(select(RestrictedSchema.name)))


def shared() -> set[str]:
    """The restricted schemas that are shared with somebody or with a group."""
    with session_scope() as db:
        return {
            ns for t in (SchemaShare, SchemaGroupShare) for ns in db.scalars(select(t.schema).join(RestrictedSchema))
        }


def _sync_shares(admin: PolarisAdmin, schemas: dict[str, list[str]]) -> int:
    """Give each shared schema a role that reads it, and delete the roles of those that are not shared any more.
    ``schemas`` has the schemas of each catalog."""
    wanted, changed = {share_role(ns): ns for ns in shared()}, 0
    there = {r for r in admin.list_principal_roles() if r.startswith(SHARE_PREFIX)}
    for role in sorted(there - set(wanted)):
        for catalog in schemas:
            admin.delete_catalog_role(catalog, role)
        admin.delete_principal_role(role)  # last, so that a failure before it is found again
        principals.role_deleted(role)
        changed += 1
    for role, ns in sorted(wanted.items()):
        if role not in there:
            admin.ensure_principal_role(role)
            changed += 1
        for catalog, existing in schemas.items():
            if ns not in existing:
                continue
            admin.ensure_catalog_role(catalog, role)
            have = {
                g.get("privilege")
                for g in admin.list_grants(catalog, role)
                if g.get("type") == "namespace" and g.get("namespace") == [ns]
            }
            missing = [x for x in READER_DATA_PRIVILEGES if x not in have]
            if missing:
                admin.assign_catalog_role(role, catalog, role)  # first: as long as a grant is missing, it is done again
            for priv in missing:
                admin.grant_namespace_privilege(catalog, role, ns, priv)
                changed += 1
    return changed


def _schemas(environment: str) -> list[str]:
    from .catalog import get_catalog

    return sorted({ns[0] for ns in get_catalog("write", environment).list_namespaces()})


def _granted(admin: PolarisAdmin, catalog: str) -> tuple[set[str], set[tuple[str, str]]]:
    """The readers' data privileges on the whole catalog, and as (schema, privilege) on single schemas. Grants on
    nested schemas or single tables, which this platform never makes, are left alone."""
    everywhere, single = set(), set()
    for g in admin.list_grants(catalog, READER_CATALOG_ROLE):
        priv, ns = g.get("privilege", ""), g.get("namespace") or []
        if g.get("type") == "catalog" and priv in READER_DATA_PRIVILEGES:
            everywhere.add(priv)
        elif g.get("type") == "namespace" and len(ns) == 1:
            single.add((ns[0], priv))
    return everywhere, single


def sync(
    admin: PolarisAdmin | None = None, schemas: Callable[[str], list[str]] | None = None, force: bool = False
) -> int:
    """Make the readers' grants in Polaris match the restrictions; returns how many grants changed. Without any
    restriction there is nothing to keep up to date, so that is only looked at with ``force``."""
    changed = 0
    with _lock:
        hidden = names()  # read under the lock: an older list must not be applied after a newer one
        if not hidden and not force:
            return 0
        admin = admin or PolarisAdmin()
        s = get_settings()
        existing = {s.catalog_for(env): (schemas or _schemas)(env) if hidden else [] for env in s.environments}
        for catalog, there in existing.items():
            everywhere, single = _granted(admin, catalog)
            wanted: set[tuple[str, str]] = set()
            if hidden:
                shown = [n for n in there if n not in hidden]
                wanted = {(n, priv) for n in shown for priv in READER_DATA_PRIVILEGES}
            # Hide first, then show the rest: a failure in between leaves readers with less, never with more.
            for ns, priv in sorted(x for x in single if x[0] in hidden):
                admin.revoke_namespace_privilege(catalog, READER_CATALOG_ROLE, ns, priv)
                changed += 1
            for priv in sorted(everywhere) if hidden else []:
                admin.revoke_catalog_privilege(catalog, READER_CATALOG_ROLE, priv)
                changed += 1
            for priv in [] if hidden else [x for x in READER_DATA_PRIVILEGES if x not in everywhere]:
                admin.grant_catalog_privilege(catalog, READER_CATALOG_ROLE, priv)
                changed += 1
            for ns, priv in sorted(wanted - single):
                admin.grant_namespace_privilege(catalog, READER_CATALOG_ROLE, ns, priv)
                changed += 1
            for ns, priv in sorted(x for x in single - wanted if x[0] not in hidden):
                admin.revoke_namespace_privilege(catalog, READER_CATALOG_ROLE, ns, priv)
                changed += 1
        changed += _sync_shares(admin, existing)
    if changed:
        log.info("changed %d grants of readers for %d restricted schemas", changed, len(hidden))
    return changed


def forget_sessions() -> None:
    """Drop open catalog sessions, which may hold table credentials from before the change."""
    from .. import assistant
    from .catalog import reset_catalog_cache
    from .query import query_service

    reset_catalog_cache()
    query_service().reset()
    assistant.learn_columns()


def enforced(admin: PolarisAdmin | None = None) -> set[str]:
    """The restricted schemas that Polaris really hides from readers now, in every environment."""
    hidden = names()
    if not hidden:
        return set()
    admin, s = admin or PolarisAdmin(), get_settings()
    for env in s.environments:
        everywhere, single = _granted(admin, s.catalog_for(env))
        if everywhere:
            return set()
        hidden -= {ns for ns, _ in single}
    return hidden


def why_denied(sql: str) -> str | None:
    """A sentence for people whose query the catalog refused, when it names a restricted schema."""
    words = set(re.findall(r"[a-z0-9_]+", sql.lower()))
    hit = sorted(names() & words)
    return f"{', '.join(hit)} is restricted to engineers and admins. An admin can share it with you." if hit else None


def visible_tables(cat: Any, ns: Any) -> list[Any]:
    """The tables of a schema, or none when the caller may not see them."""
    from pyiceberg.exceptions import ForbiddenError

    try:
        return list(cat.list_tables(ns))
    except ForbiddenError:
        return []
