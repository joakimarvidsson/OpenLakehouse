import jwt
import pytest
from openlakehouse.config import get_settings
from openlakehouse.db import User
from openlakehouse.security import (
    Principal,
    decrypt_secret,
    encrypt_secret,
    hash_password,
    issue_token,
    verify_password,
)


def test_password_hash_roundtrip():
    h = hash_password("correct horse battery staple")
    assert h.startswith("$argon2id$")
    assert verify_password(h, "correct horse battery staple")
    assert not verify_password(h, "wrong")


def test_secret_encryption_roundtrip():
    tok = encrypt_secret("s3cr3t")
    assert "s3cr3t" not in tok
    assert decrypt_secret(tok) == "s3cr3t"


def test_token_claims_and_signature():
    u = User(id="abc", username="ana", role="analyst")
    token, ttl = issue_token(u)
    claims = jwt.decode(
        token, get_settings().jwt_secret.get_secret_value(), algorithms=["HS256"], issuer="openlakehouse"
    )
    assert claims["sub"] == "abc" and claims["role"] == "analyst" and ttl > 0
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.decode(token, "another-secret-another-secret-0123456789", algorithms=["HS256"])


@pytest.mark.parametrize(
    "role,minimum,ok",
    [
        ("viewer", "analyst", False),
        ("analyst", "analyst", True),
        ("engineer", "analyst", True),
        ("analyst", "engineer", False),
        ("admin", "engineer", True),
        ("engineer", "admin", False),
    ],
)
def test_role_hierarchy(role, minimum, ok):
    assert Principal("1", "u", role).has_role(minimum) is ok
