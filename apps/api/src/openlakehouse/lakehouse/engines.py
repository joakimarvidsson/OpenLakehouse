"""Catalog principals and rendered secrets for the additional engines (Trino, Spark; ADR-0018).

Each engine gets its own pair of Polaris principals, attached to the same principal roles as the
control plane's (``olh_readers`` / ``olh_writers``), so Polaris stays the enforcement point and an
engine's credentials can be rotated or revoked on their own:

* ``olh_trino_reader`` / ``olh_trino_writer`` → Trino catalogs ``lakehouse`` / ``lakehouse_rw``
* ``olh_spark_reader`` / ``olh_spark_writer`` → Spark catalogs ``lakehouse`` / ``lakehouse_rw``

The secrets are stored Fernet-encrypted in the control-plane DB (like the API's own principals) and
rendered at API start into one small volume per engine (``engine_secrets_dir/<engine>/``), which only
the API and that engine mount. Engines read them at container start; nothing is baked into images
or committed. Trino additionally gets a password file (PBKDF2 hashes only) for its two service users,
an internal shared secret, and a self-signed TLS certificate: Trino only accepts passwords over HTTPS,
and the API verifies the coordinator against that certificate (``tls-cert.pem``).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import ipaddress
import logging
import os
import secrets
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from ..config import Settings, get_settings
from .polaris import ClientCredential

log = logging.getLogger(__name__)

ENGINE_PRINCIPALS: dict[str, dict[str, str]] = {
    # engine -> {principal: principal role}
    "trino": {"olh_trino_reader": "olh_readers", "olh_trino_writer": "olh_writers"},
    "spark": {"olh_spark_reader": "olh_readers", "olh_spark_writer": "olh_writers"},
}
TRINO_SHARED_SECRET = "trino_shared_secret"  # noqa: S105 — the DB row name, not a secret
TRINO_USERS = ("olh_ro", "olh_rw")
PBKDF2_ITERATIONS = 100_000
TLS_KEYSTORE = "tls.pem"  # private key + certificate, read by Trino (http-server.https.keystore.path)
TLS_CERT = "tls-cert.pem"  # certificate only, used by clients (the API) to verify the coordinator
TLS_DAYS = 825
TLS_RENEW_DAYS = 30


def configured_engines(s: Settings | None = None) -> list[str]:
    s = s or get_settings()
    out = []
    if s.trino_url:
        out.append("trino")
    if s.spark_connect_url:
        out.append("spark")
    return out


def pbkdf2_entry(user: str, password: str, salt: bytes | None = None, iterations: int = PBKDF2_ITERATIONS) -> str:
    """One line of a Trino password file in its PBKDF2 format: ``user:iterations:salt_hex:hash_hex``
    (lower-case hex). Trino 483 verifies with PBKDF2WithHmacSHA1, key length = hash length; the
    password file is readable only by the api and trino containers."""
    salt = salt if salt is not None else secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha1", password.encode(), salt, iterations, dklen=32)
    return f"{user}:{iterations}:{salt.hex()}:{digest.hex()}"


def _write(path: Path, content: str) -> None:
    """Atomic write (engines may read while the API restarts). Mode 0644: the volume is mounted only
    into the API and the one engine, whose process runs as a different uid."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w") as f:
        f.write(content)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def trino_cert_path(s: Settings | None = None) -> Path:
    return (s or get_settings()).engine_secrets_dir / "trino" / TLS_CERT


def ensure_tls(directory: Path, host: str = "trino") -> bool:
    """Create the coordinator's self-signed certificate unless a valid one exists. Returns True when a
    new certificate was written (Trino must then be restarted to pick it up)."""
    cert_path = directory / TLS_CERT
    if (directory / TLS_KEYSTORE).exists() and cert_path.exists():
        try:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            left = cert.not_valid_after_utc - dt.datetime.now(dt.UTC)
            if left > dt.timedelta(days=TLS_RENEW_DAYS):
                return False
        except ValueError:
            pass
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=TLS_DAYS))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(host), x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        # Self-signed and used as its own trust anchor; the extensions satisfy strict X.509 verification.
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM).decode()
    key_pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    _write(directory / TLS_KEYSTORE, key_pem + cert_pem)
    _write(cert_path, cert_pem)
    return True


def render_trino(directory: Path, creds: dict[str, ClientCredential], shared_secret: str, s: Settings) -> list[str]:
    """Write ``catalog.env`` (Polaris credentials + shared secret), ``password.db`` and the TLS files."""
    missing = [u for u, p in (("olh_ro", s.trino_ro_password), ("olh_rw", s.trino_rw_password)) if p is None]
    if missing:
        raise RuntimeError(f"Trino is configured but passwords are missing for {missing} (run ./olh up --profile full)")
    assert s.trino_ro_password is not None and s.trino_rw_password is not None
    env = (
        f"OLH_TRINO_READER_CREDENTIAL={creds['olh_trino_reader'].credential}\n"
        f"OLH_TRINO_WRITER_CREDENTIAL={creds['olh_trino_writer'].credential}\n"
        f"OLH_TRINO_SHARED_SECRET={shared_secret}\n"
    )
    pw = (
        pbkdf2_entry("olh_ro", s.trino_ro_password.get_secret_value())
        + "\n"
        + pbkdf2_entry("olh_rw", s.trino_rw_password.get_secret_value())
        + "\n"
    )
    _write(directory / "catalog.env", env)
    _write(directory / "password.db", pw)
    if ensure_tls(directory):
        log.info("generated a new TLS certificate for Trino (%s)", directory / TLS_CERT)
    return ["catalog.env", "password.db", TLS_KEYSTORE, TLS_CERT]


def render_spark(directory: Path, creds: dict[str, ClientCredential]) -> list[str]:
    env = (
        f"OLH_SPARK_READER_CREDENTIAL={creds['olh_spark_reader'].credential}\n"
        f"OLH_SPARK_WRITER_CREDENTIAL={creds['olh_spark_writer'].credential}\n"
    )
    _write(directory / "catalog.env", env)
    return ["catalog.env"]


def _has_credential(name: str) -> bool:
    from .polaris import load_credential

    try:
        load_credential(name)
        return True
    except RuntimeError:
        return False


def ensure_engine_secrets(admin, s: Settings | None = None, rotate: bool = False) -> list[str]:
    """Create (or rotate) the configured engines' principals and render their secret files.

    ``admin`` is a :class:`PolarisAdmin`. Returns the principals that were created or rotated."""
    from .polaris import _store_credential, load_credential

    s = s or get_settings()
    changed: list[str] = []
    for engine in configured_engines(s):
        creds: dict[str, ClientCredential] = {}
        for principal, prole in ENGINE_PRINCIPALS[engine].items():
            cred = admin.ensure_principal(principal)
            if cred is not None:
                _store_credential(principal, cred)
                changed.append(principal)
            elif rotate or not _has_credential(principal):
                # Rotation requested, or the principal exists but its secret was lost (fresh DB).
                _store_credential(principal, admin.rotate_principal(principal), rotated=True)
                changed.append(principal)
            admin.assign_principal_role(principal, prole)
            creds[principal] = load_credential(principal)
        directory = s.engine_secrets_dir / engine
        if engine == "trino":
            try:
                shared = load_credential(TRINO_SHARED_SECRET).client_secret
            except RuntimeError:
                shared = secrets.token_urlsafe(48)
                _store_credential(TRINO_SHARED_SECRET, ClientCredential("trino", shared))
            files = render_trino(directory, creds, shared, s)
        else:
            files = render_spark(directory, creds)
        log.info("rendered %s secrets: %s", engine, ", ".join(str(directory / f) for f in files))
    return changed
