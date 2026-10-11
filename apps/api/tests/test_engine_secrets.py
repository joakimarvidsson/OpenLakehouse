"""Engine principals and rendered secret files (ADR-0018)."""

import hashlib

import pytest
from openlakehouse.config import get_settings
from openlakehouse.lakehouse import engines
from openlakehouse.lakehouse.polaris import ClientCredential


class FakeAdmin:
    def __init__(self):
        self.principals: dict[str, int] = {}
        self.roles: list[tuple[str, str]] = []

    def ensure_principal(self, name):
        if name in self.principals:
            return None
        self.principals[name] = 1
        return ClientCredential(f"id-{name}", f"secret-{name}-1")

    def rotate_principal(self, name):
        self.principals[name] += 1
        return ClientCredential(f"id-{name}", f"secret-{name}-{self.principals[name]}")

    def assign_principal_role(self, principal, role):
        self.roles.append((principal, role))


def test_pbkdf2_entry_format():
    line = engines.pbkdf2_entry("olh_ro", "pw", salt=b"\x01" * 16, iterations=1000)
    user, it, salt, digest = line.split(":")
    assert (user, it, salt) == ("olh_ro", "1000", "01" * 16)
    assert digest == hashlib.pbkdf2_hmac("sha1", b"pw", b"\x01" * 16, 1000, dklen=32).hex()


def test_no_engines_configured_renders_nothing(control_db, tmp_path, monkeypatch):
    monkeypatch.setenv("OLH_ENGINE_SECRETS_DIR", str(tmp_path / "engines"))
    get_settings.cache_clear()
    admin = FakeAdmin()
    assert engines.ensure_engine_secrets(admin) == []
    assert admin.principals == {} and not (tmp_path / "engines").exists()


@pytest.fixture
def full_profile(control_db, tmp_path, monkeypatch):
    monkeypatch.setenv("OLH_ENGINE_SECRETS_DIR", str(tmp_path / "engines"))
    monkeypatch.setenv("OLH_TRINO_URL", "http://trino:8080")
    monkeypatch.setenv("OLH_TRINO_RO_PASSWORD", "ro-pass")
    monkeypatch.setenv("OLH_TRINO_RW_PASSWORD", "rw-pass")
    monkeypatch.setenv("OLH_SPARK_CONNECT_URL", "sc://spark:15002")
    get_settings.cache_clear()
    yield tmp_path / "engines"
    get_settings.cache_clear()


def _env(path):
    return dict(line.split("=", 1) for line in path.read_text().splitlines())


def test_engine_principals_and_files(full_profile):
    admin = FakeAdmin()
    created = engines.ensure_engine_secrets(admin)
    assert sorted(created) == sorted(p for e in engines.ENGINE_PRINCIPALS.values() for p in e)
    # same principal roles as the control plane's principals: Polaris enforces read vs write
    assert ("olh_trino_reader", "olh_readers") in admin.roles and ("olh_spark_writer", "olh_writers") in admin.roles

    trino_env = _env(full_profile / "trino" / "catalog.env")
    assert trino_env["OLH_TRINO_READER_CREDENTIAL"] == "id-olh_trino_reader:secret-olh_trino_reader-1"
    assert trino_env["OLH_TRINO_WRITER_CREDENTIAL"] == "id-olh_trino_writer:secret-olh_trino_writer-1"
    assert len(trino_env["OLH_TRINO_SHARED_SECRET"]) >= 32
    pw = (full_profile / "trino" / "password.db").read_text()
    assert "ro-pass" not in pw and "rw-pass" not in pw  # hashes only
    users = {line.split(":")[0]: line for line in pw.splitlines()}
    assert set(users) == {"olh_ro", "olh_rw"}
    _, it, salt, digest = users["olh_rw"].split(":")
    assert hashlib.pbkdf2_hmac("sha1", b"rw-pass", bytes.fromhex(salt), int(it), dklen=32).hex() == digest

    spark_env = _env(full_profile / "spark" / "catalog.env")
    assert set(spark_env) == {"OLH_SPARK_READER_CREDENTIAL", "OLH_SPARK_WRITER_CREDENTIAL"}
    assert (full_profile / "spark" / "catalog.env").stat().st_mode & 0o777 == 0o644

    # idempotent: a restart re-renders the same credentials and keeps the shared secret
    assert engines.ensure_engine_secrets(admin) == []
    again = _env(full_profile / "trino" / "catalog.env")
    assert again == trino_env

    # rotation issues new secrets for every engine principal
    rotated = engines.ensure_engine_secrets(admin, rotate=True)
    assert len(rotated) == 4
    assert _env(full_profile / "trino" / "catalog.env")["OLH_TRINO_READER_CREDENTIAL"].endswith("-2")


def test_lost_secret_is_rotated(full_profile):
    admin = FakeAdmin()
    admin.principals = {p: 1 for e in engines.ENGINE_PRINCIPALS.values() for p in e}  # exist in Polaris only
    created = engines.ensure_engine_secrets(admin)
    assert len(created) == 4
    assert _env(full_profile / "spark" / "catalog.env")["OLH_SPARK_READER_CREDENTIAL"].endswith("-2")


def test_missing_trino_passwords_fail_loudly(full_profile, monkeypatch):
    monkeypatch.delenv("OLH_TRINO_RW_PASSWORD")
    get_settings.cache_clear()
    with pytest.raises(RuntimeError, match="olh_rw"):
        engines.ensure_engine_secrets(FakeAdmin())
