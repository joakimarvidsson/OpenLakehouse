"""Service accounts and API tokens (M6 part 1, ADR-0024).

Token format: ``olh_<id>_<secret>``. ``id`` is 16 hex characters (a public lookup key, never secret); ``secret`` is
256 bits from ``secrets.token_urlsafe``. Only ``SHA-256(salt || secret)`` and the random salt are stored, so a
database dump cannot be replayed. The fast hash is adequate here because the secret is a full-entropy random value,
not a human password (argon2 is used for passwords). The plaintext token is returned once, by the create call.

Rules enforced here and in the router:
* a token's role is no higher than its creator's role at creation, and is capped by the creator's *current* role
  on every use (demoting or disabling the creator takes effect immediately);
* tokens are checked on every request: revoked, expired, disabled-service-account and disabled-creator tokens are
  refused with 401 (the same answer as an unknown token, so nothing leaks about which one it was);
* tokens cannot create or revoke tokens or service accounts (session logins only, like notebook tokens).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import ApiToken, ServiceAccount, User

TOKEN_PREFIX = "olh_"  # noqa: S105 — format marker, not a secret
TOKEN_SCOPE = "api_token"  # noqa: S105 — scope label, not a secret
MAX_EXPIRY_DAYS = 365
LAST_USED_RESOLUTION = timedelta(minutes=1)
_ID_LEN = 16
_ROLE_ORDER = ("viewer", "analyst", "engineer", "admin")
ROLE_RANK = {r: i for i, r in enumerate(_ROLE_ORDER)}


def looks_like_api_token(value: str) -> bool:
    return value.startswith(TOKEN_PREFIX)


def hash_secret(salt_hex: str, secret: str) -> str:
    return hashlib.sha256(bytes.fromhex(salt_hex) + secret.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class NewToken:
    plaintext: str  # shown once; never stored
    token_id: str
    salt: str
    secret_hash: str


def mint() -> NewToken:
    token_id = secrets.token_hex(_ID_LEN // 2)
    secret = secrets.token_urlsafe(32)
    salt = secrets.token_hex(16)
    return NewToken(f"{TOKEN_PREFIX}{token_id}_{secret}", token_id, salt, hash_secret(salt, secret))


def parse(token: str) -> tuple[str, str] | None:
    """Split a presented token into (id, secret); None when the shape is wrong."""
    if not token.startswith(TOKEN_PREFIX):
        return None
    body = token[len(TOKEN_PREFIX) :]
    token_id, sep, secret = body[:_ID_LEN], body[_ID_LEN : _ID_LEN + 1], body[_ID_LEN + 1 :]
    if sep != "_" or not secret or len(token_id) != _ID_LEN:
        return None
    if any(c not in "0123456789abcdef" for c in token_id):
        return None
    return token_id, secret


def _aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def effective_role(token_role: str, owner_role: str) -> str:
    return token_role if ROLE_RANK[token_role] <= ROLE_RANK[owner_role] else owner_role


def status_of(tok: ApiToken, sa: ServiceAccount | None, owner: User | None, now: datetime | None = None) -> str:
    now = now or datetime.now(UTC)
    if tok.revoked_at is not None:
        return "revoked"
    if owner is None or owner.disabled or sa is None or sa.disabled:
        return "disabled"
    exp = _aware(tok.expires_at)
    if exp is not None and exp <= now:
        return "expired"
    return "active"


def resolve(token: str, db: Session):
    """Return the request principal for a valid API token, or None (never says why it was refused)."""
    from .security import Principal  # local import: security imports this module

    parsed = parse(token)
    if parsed is None:
        return None
    token_id, secret = parsed
    tok = db.get(ApiToken, token_id)
    if tok is None:
        return None
    sa = db.get(ServiceAccount, tok.service_account_id)
    owner = db.get(User, tok.owner_id)
    if status_of(tok, sa, owner) != "active":
        return None
    if not hmac.compare_digest(hash_secret(tok.salt, secret), tok.secret_hash):
        return None
    now = datetime.now(UTC)
    last = _aware(tok.last_used_at)
    if last is None or now - last >= LAST_USED_RESOLUTION:
        tok.last_used_at = now
        db.commit()
    return Principal(
        id=sa.id,
        username=f"svc:{sa.name}",
        role=effective_role(tok.role, owner.role),
        scope=TOKEN_SCOPE,
    )


def list_visible(db: Session, viewer_id: str, viewer_is_admin: bool) -> list[tuple[ApiToken, ServiceAccount, User]]:
    stmt = (
        select(ApiToken, ServiceAccount, User)
        .join(ServiceAccount, ServiceAccount.id == ApiToken.service_account_id)
        .join(User, User.id == ApiToken.owner_id)
    )
    if not viewer_is_admin:
        stmt = stmt.where(ApiToken.owner_id == viewer_id)
    return [tuple(row) for row in db.execute(stmt.order_by(ApiToken.created_at.desc())).all()]
