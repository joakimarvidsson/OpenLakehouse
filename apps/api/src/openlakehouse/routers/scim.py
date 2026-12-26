"""SCIM 2.0 provisioning (RFC 7643/7644, ADR-0039).

The identity provider creates, updates, deactivates and deletes users and pushes group memberships. Roles follow
groups through ``OLH_OIDC_ROLE_MAP`` (the mapping single sign-on uses), so a user's access is the same whether it
came from a sign-in or from provisioning. Deactivating or deleting a user disables the account, ends its sessions
and removes its catalog principal at once; accounts are never hard-deleted (the audit trail keeps its name).

Authentication: ``Authorization: Bearer <OLH_SCIM_TOKEN>``. Without that setting every endpoint answers 404.
SCIM-provisioned users sign in with single sign-on only (no password).
"""

from __future__ import annotations

import hmac
import re
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .. import oidc
from ..config import get_settings
from ..db import SchemaGroupShare, ScimGroup, ScimGroupMember, User, get_db
from ..lakehouse import principals
from ..security import ROLE_RANK, ROLES, audit, revoke_sessions

router = APIRouter(prefix="/scim/v2", tags=["scim"])

USER_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:User"
GROUP_SCHEMA = "urn:ietf:params:scim:schemas:core:2.0:Group"
LIST_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:ListResponse"
PATCH_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:PatchOp"
ERROR_SCHEMA = "urn:ietf:params:scim:api:messages:2.0:Error"
MEDIA = "application/scim+json"
MAX_PAGE = 200
_USERNAME_OK = re.compile(r"^[A-Za-z0-9._@-]{1,64}$")
_FILTER = re.compile(r'^\s*(\w+)\s+eq\s+"((?:[^"\\]|\\.)*)"\s*$', re.I)


class ScimError(Exception):
    def __init__(self, status: int, detail: str, scim_type: str | None = None) -> None:
        super().__init__(detail)
        self.status, self.detail, self.scim_type = status, detail, scim_type


def scim_error_response(exc: ScimError) -> JSONResponse:
    body: dict[str, Any] = {"schemas": [ERROR_SCHEMA], "status": str(exc.status), "detail": exc.detail}
    if exc.scim_type:
        body["scimType"] = exc.scim_type
    return JSONResponse(body, status_code=exc.status, media_type=MEDIA)


def _ok(body: dict[str, Any], status: int = 200) -> JSONResponse:
    return JSONResponse(body, status_code=status, media_type=MEDIA)


def require_scim(request: Request) -> None:
    token = get_settings().scim_token
    if token is None:
        raise ScimError(404, "SCIM provisioning is not enabled")
    auth = request.headers.get("authorization", "")
    given = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not given or not hmac.compare_digest(given.encode(), token.get_secret_value().encode()):
        audit("scim.auth", "denied", None, request.url.path, "invalid SCIM token")
        raise ScimError(401, "Invalid SCIM token")


Scim = Annotated[None, Depends(require_scim)]
Db = Annotated[Session, Depends(get_db)]


async def _body(request: Request) -> dict[str, Any]:
    try:
        data = await request.json()
    except ValueError:
        raise ScimError(400, "Body is not JSON", "invalidSyntax") from None
    if not isinstance(data, dict):
        raise ScimError(400, "Body must be a JSON object", "invalidSyntax")
    return data


def _base(request: Request) -> str:
    return str(request.base_url).rstrip("/") + "/api/scim/v2"


# ---- roles ------------------------------------------------------------------------------------------------------


def role_for(db: Session, user: User) -> str | None:
    """The highest role any of the user's SCIM groups maps to, else OLH_OIDC_DEFAULT_ROLE, else None."""
    names = set(
        db.scalars(
            select(ScimGroup.display_name)
            .join(ScimGroupMember, ScimGroupMember.group_id == ScimGroup.id)
            .where(ScimGroupMember.user_id == user.id)
        )
    )
    granted = [role for value, role in oidc.role_map() if value in names]
    if granted:
        return max(granted, key=ROLE_RANK.__getitem__)
    default = get_settings().oidc_default_role.strip()
    return default if default in ROLES else None


def apply_access(db: Session, user: User, actor: str = "scim", shares: bool = False) -> None:
    """Recompute role and enabled state of a SCIM user; end sessions and catalog access when it loses either.
    ``shares``: a group with access to a restricted schema gained or lost this user (ADR-0114)."""
    role = role_for(db, user)
    enabled = bool(user.scim_active) and role is not None
    was_enabled, old_role = not user.disabled, user.role
    if role is not None:
        user.role = role
    user.disabled = not enabled
    if was_enabled and not enabled:
        revoke_sessions(user)
    db.commit()
    if was_enabled != enabled or old_role != user.role:
        audit(
            "scim.user.access",
            "allowed",
            user.username,
            user.id,
            f"{actor}: role {old_role} -> {user.role}, enabled {was_enabled} -> {enabled}",
        )
    elif not (shares and enabled):
        return
    principals.access_changed(user.id, user.username, user.role if enabled else None)


# ---- representations ---------------------------------------------------------------------------------------------


def user_resource(db: Session, user: User, base: str) -> dict[str, Any]:
    groups = db.execute(
        select(ScimGroup.id, ScimGroup.display_name)
        .join(ScimGroupMember, ScimGroupMember.group_id == ScimGroup.id)
        .where(ScimGroupMember.user_id == user.id)
    ).all()
    out: dict[str, Any] = {
        "schemas": [USER_SCHEMA],
        "id": user.id,
        "userName": user.username,
        "displayName": user.display_name or user.username,
        "name": {"formatted": user.display_name or user.username},
        "active": bool(user.scim_active) if user.scim_active is not None else not user.disabled,
        "groups": [{"value": gid, "display": name, "$ref": f"{base}/Groups/{gid}"} for gid, name in groups],
        "roles": [{"value": user.role, "primary": True}],
        "meta": {
            "resourceType": "User",
            "created": user.created_at.isoformat() if user.created_at else None,
            "location": f"{base}/Users/{user.id}",
        },
    }
    if user.scim_external_id:
        out["externalId"] = user.scim_external_id
    return out


def group_resource(db: Session, group: ScimGroup, base: str, members: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {
        "schemas": [GROUP_SCHEMA],
        "id": group.id,
        "displayName": group.display_name,
        "meta": {"resourceType": "Group", "location": f"{base}/Groups/{group.id}"},
    }
    if members:
        rows = db.execute(
            select(User.id, User.username)
            .join(ScimGroupMember, ScimGroupMember.user_id == User.id)
            .where(ScimGroupMember.group_id == group.id)
        ).all()
        out["members"] = [{"value": uid, "display": name, "$ref": f"{base}/Users/{uid}"} for uid, name in rows]
    if group.external_id:
        out["externalId"] = group.external_id
    return out


def _list(resources: list[dict[str, Any]], total: int, start: int) -> JSONResponse:
    return _ok(
        {
            "schemas": [LIST_SCHEMA],
            "totalResults": total,
            "startIndex": start,
            "itemsPerPage": len(resources),
            "Resources": resources,
        }
    )


def _paging(request: Request) -> tuple[int, int]:
    try:
        start = max(1, int(request.query_params.get("startIndex", 1)))
        count = max(0, min(MAX_PAGE, int(request.query_params.get("count", 100))))
    except ValueError:
        raise ScimError(400, "startIndex and count must be integers", "invalidValue") from None
    return start, count


def _filter(request: Request, allowed: dict[str, Any]):
    raw = request.query_params.get("filter")
    if not raw:
        return None
    m = _FILTER.match(raw)
    if not m or m.group(1).lower() not in {k.lower() for k in allowed}:
        supported = ", ".join(f'{k} eq "…"' for k in allowed)
        raise ScimError(400, f"Unsupported filter; use one of: {supported}", "invalidFilter")
    column = next(v for k, v in allowed.items() if k.lower() == m.group(1).lower())
    value = m.group(2).replace('\\"', '"')
    return func.lower(column) == value.lower() if m.group(1).lower() == "username" else column == value


# ---- discovery ---------------------------------------------------------------------------------------------------


@router.get("/ServiceProviderConfig")
def service_provider_config(_: Scim) -> JSONResponse:
    return _ok(
        {
            "schemas": ["urn:ietf:params:scim:schemas:core:2.0:ServiceProviderConfig"],
            "patch": {"supported": True},
            "bulk": {"supported": False, "maxOperations": 0, "maxPayloadSize": 0},
            "filter": {"supported": True, "maxResults": MAX_PAGE},
            "changePassword": {"supported": False},
            "sort": {"supported": False},
            "etag": {"supported": False},
            "authenticationSchemes": [
                {"type": "oauthbearertoken", "name": "Bearer token", "description": "OLH_SCIM_TOKEN", "primary": True}
            ],
        }
    )


@router.get("/ResourceTypes")
def resource_types(_: Scim, request: Request) -> JSONResponse:
    base = _base(request)
    types = [
        {"id": "User", "name": "User", "endpoint": "/Users", "schema": USER_SCHEMA},
        {"id": "Group", "name": "Group", "endpoint": "/Groups", "schema": GROUP_SCHEMA},
    ]
    for t in types:
        t["schemas"] = ["urn:ietf:params:scim:schemas:core:2.0:ResourceType"]
        t["meta"] = {"resourceType": "ResourceType", "location": f"{base}/ResourceTypes/{t['id']}"}
    return _list(types, len(types), 1)


@router.get("/Schemas")
def schemas(_: Scim) -> JSONResponse:
    res = [
        {"id": USER_SCHEMA, "name": "User", "attributes": [{"name": n} for n in ("userName", "displayName", "active")]},
        {"id": GROUP_SCHEMA, "name": "Group", "attributes": [{"name": n} for n in ("displayName", "members")]},
    ]
    return _list(res, len(res), 1)


# ---- users -------------------------------------------------------------------------------------------------------


def _get_user(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None or user.scim_active is None:  # only SCIM-managed accounts are visible here
        raise ScimError(404, f"User {user_id} not found")
    return user


def _display(data: dict[str, Any]) -> str | None:
    if isinstance(data.get("displayName"), str):
        return data["displayName"]
    name = data.get("name")
    if isinstance(name, dict):
        if isinstance(name.get("formatted"), str):
            return name["formatted"]
        parts = [name.get("givenName"), name.get("familyName")]
        if any(isinstance(p, str) for p in parts):
            return " ".join(p for p in parts if isinstance(p, str))
    return None


def _set_user_fields(db: Session, user: User, data: dict[str, Any]) -> None:
    if "userName" in data:
        username = str(data["userName"] or "").strip()
        if not _USERNAME_OK.match(username):
            raise ScimError(400, "userName must be 1-64 of A-Z a-z 0-9 . _ @ -", "invalidValue")
        clash = db.scalar(select(User).where(func.lower(User.username) == username.lower(), User.id != user.id))
        if clash is not None:
            raise ScimError(409, f"userName {username} is taken", "uniqueness")
        user.username = username
    display = _display(data)
    if display is not None:
        user.display_name = display[:128]
    if "externalId" in data:
        user.scim_external_id = str(data["externalId"])[:256] if data["externalId"] is not None else None
    if "active" in data:
        active = data["active"]
        if isinstance(active, str):
            active = active.lower() == "true"
        user.scim_active = bool(active)


@router.get("/Users")
def list_users(_: Scim, request: Request, db: Db) -> JSONResponse:
    start, count = _paging(request)
    cond = _filter(request, {"userName": User.username, "externalId": User.scim_external_id})
    q = select(User).where(User.scim_active.is_not(None))
    if cond is not None:
        q = q.where(cond)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    users = db.scalars(q.order_by(User.created_at, User.id).offset(start - 1).limit(count)).all()
    base = _base(request)
    return _list([user_resource(db, u, base) for u in users], total, start)


@router.post("/Users")
async def create_user(_: Scim, request: Request, db: Db) -> JSONResponse:
    data = await _body(request)
    if not data.get("userName"):
        raise ScimError(400, "userName is required", "invalidValue")
    existing = db.scalar(select(User).where(func.lower(User.username) == str(data["userName"]).strip().lower()))
    if existing is not None:
        # Never take over an existing account (local or created by another route) by name.
        raise ScimError(409, f"userName {data['userName']} already exists", "uniqueness")
    user = User(
        username="",
        display_name="",
        password_hash="!sso",  # noqa: S106 — not a password: provisioned users sign in with single sign-on
        role="viewer",
        auth_source="oidc",
        disabled=True,
        scim_active=True,
    )
    data.setdefault("active", True)
    _set_user_fields(db, user, data)
    db.add(user)
    db.commit()
    audit("scim.user.create", "allowed", user.username, user.id, f"externalId={user.scim_external_id}")
    apply_access(db, user)
    resp = _ok(user_resource(db, user, _base(request)), 201)
    resp.headers["Location"] = f"{_base(request)}/Users/{user.id}"
    return resp


@router.get("/Users/{user_id}")
def get_user(_: Scim, user_id: str, request: Request, db: Db) -> JSONResponse:
    return _ok(user_resource(db, _get_user(db, user_id), _base(request)))


@router.put("/Users/{user_id}")
async def replace_user(_: Scim, user_id: str, request: Request, db: Db) -> JSONResponse:
    user = _get_user(db, user_id)
    data = await _body(request)
    data.setdefault("active", True)
    _set_user_fields(db, user, data)
    db.commit()
    audit("scim.user.update", "allowed", user.username, user.id, "replace")
    apply_access(db, user)
    return _ok(user_resource(db, user, _base(request)))


@router.patch("/Users/{user_id}")
async def patch_user(_: Scim, user_id: str, request: Request, db: Db) -> JSONResponse:
    user = _get_user(db, user_id)
    data = await _body(request)
    changes: dict[str, Any] = {}
    for op in _operations(data):
        kind, path, value = op
        if kind == "remove":
            if path and path.lower() == "externalid":
                changes["externalId"] = None
            continue
        if path:
            key = {"username": "userName", "displayname": "displayName", "active": "active",
                   "externalid": "externalId", "name.formatted": "displayName"}.get(path.lower())  # fmt: skip
            if key is None:
                continue  # attributes this service does not store (emails, title...) are accepted and ignored
            changes[key] = value
        elif isinstance(value, dict):
            changes.update(value)
    _set_user_fields(db, user, changes)
    db.commit()
    audit("scim.user.update", "allowed", user.username, user.id, f"patch {sorted(changes)}")
    apply_access(db, user)
    return _ok(user_resource(db, user, _base(request)))


@router.delete("/Users/{user_id}")
def delete_user(_: Scim, user_id: str, db: Db) -> Response:
    user = _get_user(db, user_id)
    user.scim_active = False
    db.execute(delete(ScimGroupMember).where(ScimGroupMember.user_id == user.id))
    db.commit()
    apply_access(db, user)
    # Hidden from SCIM from now on; the account row stays (disabled) so audit records keep their name.
    user.scim_active = None
    user.scim_external_id = None
    db.commit()
    audit("scim.user.delete", "allowed", user.username, user.id, "deprovisioned (disabled, sessions ended)")
    return Response(status_code=204)


def _operations(data: dict[str, Any]) -> list[tuple[str, str | None, Any]]:
    ops = data.get("Operations")
    if not isinstance(ops, list) or not ops:
        raise ScimError(400, "PATCH needs a non-empty Operations list", "invalidSyntax")
    out = []
    for op in ops:
        if not isinstance(op, dict) or str(op.get("op", "")).lower() not in {"add", "replace", "remove"}:
            raise ScimError(400, "Each operation needs op add, replace or remove", "invalidSyntax")
        out.append((str(op["op"]).lower(), op.get("path"), op.get("value")))
    return out


# ---- groups ------------------------------------------------------------------------------------------------------


def _get_group(db: Session, group_id: str) -> ScimGroup:
    g = db.get(ScimGroup, group_id)
    if g is None:
        raise ScimError(404, f"Group {group_id} not found")
    return g


def _member_ids(value: Any) -> list[str]:
    items = value if isinstance(value, list) else [value] if value is not None else []
    return [str(m["value"]) for m in items if isinstance(m, dict) and m.get("value")]


def _set_members(db: Session, group: ScimGroup, add: list[str], remove: list[str], replace: bool) -> set[str]:
    """Change membership; returns the ids of users whose access must be recomputed."""
    current = set(db.scalars(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == group.id)))
    target = set(add) if replace else (current | set(add)) - set(remove)
    known: set[str] = set()
    if target:
        known = set(db.scalars(select(User.id).where(User.id.in_(target), User.scim_active.is_not(None))))
    unknown = target - known - current
    if unknown:
        raise ScimError(400, f"Unknown member(s): {', '.join(sorted(unknown))}", "invalidValue")
    for uid in current - target:
        db.execute(delete(ScimGroupMember).where(ScimGroupMember.group_id == group.id, ScimGroupMember.user_id == uid))
    for uid in target - current:
        db.add(ScimGroupMember(group_id=group.id, user_id=uid))
    db.commit()
    return current ^ target


def _shared(db: Session, group_id: str) -> bool:
    return db.scalar(select(SchemaGroupShare.schema).where(SchemaGroupShare.group_id == group_id).limit(1)) is not None


def _reapply(db: Session, user_ids: set[str], why: str, shares: bool) -> None:
    for uid in sorted(user_ids):
        user = db.get(User, uid)
        if user is not None and user.scim_active is not None:
            apply_access(db, user, why, shares)


@router.get("/Groups")
def list_groups(_: Scim, request: Request, db: Db) -> JSONResponse:
    start, count = _paging(request)
    cond = _filter(request, {"displayName": ScimGroup.display_name, "externalId": ScimGroup.external_id})
    q = select(ScimGroup)
    if cond is not None:
        q = q.where(cond)
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    groups = db.scalars(q.order_by(ScimGroup.display_name).offset(start - 1).limit(count)).all()
    members = "members" not in (request.query_params.get("excludedAttributes") or "")
    base = _base(request)
    return _list([group_resource(db, g, base, members) for g in groups], total, start)


@router.post("/Groups")
async def create_group(_: Scim, request: Request, db: Db) -> JSONResponse:
    data = await _body(request)
    name = str(data.get("displayName") or "").strip()
    if not name or len(name) > 256:
        raise ScimError(400, "displayName is required (at most 256 characters)", "invalidValue")
    if db.scalar(select(ScimGroup).where(ScimGroup.display_name == name)) is not None:
        raise ScimError(409, f"Group {name} already exists", "uniqueness")
    g = ScimGroup(display_name=name, external_id=(str(data["externalId"])[:256] if data.get("externalId") else None))
    db.add(g)
    db.commit()
    audit("scim.group.create", "allowed", None, g.id, name)
    changed = _set_members(db, g, _member_ids(data.get("members")), [], replace=True)
    _reapply(db, changed, f"group {name}", False)  # a new group has no shares yet
    resp = _ok(group_resource(db, g, _base(request)), 201)
    resp.headers["Location"] = f"{_base(request)}/Groups/{g.id}"
    return resp


@router.get("/Groups/{group_id}")
def get_group(_: Scim, group_id: str, request: Request, db: Db) -> JSONResponse:
    return _ok(group_resource(db, _get_group(db, group_id), _base(request)))


@router.put("/Groups/{group_id}")
async def replace_group(_: Scim, group_id: str, request: Request, db: Db) -> JSONResponse:
    g = _get_group(db, group_id)
    data = await _body(request)
    affected: set[str] = set()
    name = str(data.get("displayName") or g.display_name).strip()
    if name != g.display_name:
        affected |= set(db.scalars(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == g.id)))
        g.display_name = name[:256]
        db.commit()
    affected |= _set_members(db, g, _member_ids(data.get("members")), [], replace=True)
    audit("scim.group.update", "allowed", None, g.id, f"replace {g.display_name}")
    _reapply(db, affected, f"group {g.display_name}", _shared(db, g.id))
    return _ok(group_resource(db, g, _base(request)))


@router.patch("/Groups/{group_id}")
async def patch_group(_: Scim, group_id: str, request: Request, db: Db) -> JSONResponse:
    g = _get_group(db, group_id)
    data = await _body(request)
    affected: set[str] = set()
    operations = _operations(data)
    try:
        for kind, path, value in operations:
            p = (path or "").strip()
            if p.lower() == "displayname" or (not p and isinstance(value, dict) and "displayName" in value):
                new = value if isinstance(value, str) else value.get("displayName")
                affected |= set(db.scalars(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == g.id)))
                g.display_name = str(new).strip()[:256]
                db.commit()
                if not p and isinstance(value, dict) and "members" in value:
                    affected |= _set_members(db, g, _member_ids(value["members"]), [], replace=kind == "replace")
                continue
            m = re.match(r'^members(?:\[value eq "([^"]+)"\])?$', p, re.I) if p else None
            if p and m is None:
                continue
            if kind == "remove":
                ids = [m.group(1)] if m and m.group(1) else _member_ids(value)
                if m and not m.group(1) and value is None:  # remove all members
                    ids = list(db.scalars(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == g.id)))
                affected |= _set_members(db, g, [], ids, replace=False)
            else:
                members = value.get("members") if not p and isinstance(value, dict) else value
                affected |= _set_members(db, g, _member_ids(members), [], replace=kind == "replace")
    finally:  # what an operation changed holds, also when a later one is refused
        _reapply(db, affected, f"group {g.display_name}", _shared(db, g.id))
    audit("scim.group.update", "allowed", None, g.id, f"patch {g.display_name}")
    return _ok(group_resource(db, g, _base(request)))


@router.delete("/Groups/{group_id}")
def delete_group(_: Scim, group_id: str, db: Db) -> Response:
    g = _get_group(db, group_id)
    members = set(db.scalars(select(ScimGroupMember.user_id).where(ScimGroupMember.group_id == g.id)))
    name, shares = g.display_name, _shared(db, g.id)
    db.execute(delete(SchemaGroupShare).where(SchemaGroupShare.group_id == group_id))
    db.delete(g)
    db.execute(delete(ScimGroupMember).where(ScimGroupMember.group_id == group_id))
    db.commit()
    audit("scim.group.delete", "allowed", None, group_id, name)
    _reapply(db, members, f"group {name} deleted", shares)
    return Response(status_code=204)
