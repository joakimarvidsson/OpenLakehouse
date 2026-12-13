"""Local certificate authority and web server certificate for the TLS front door (ADR-0024, M6 part 1).

Runs as the one-shot ``tls-init`` service (root, same image as the API) before nginx starts:

* ``ensure``: create the CA when missing; issue the server certificate when missing, when its SAN list differs from
  ``OLH_TLS_HOSTS``, or when it expires within 30 days. Never replaces an existing CA.
* ``rotate``: issue a new server certificate from the existing CA (the web container must be restarted).
* ``new-ca``: replace the CA as well. Every client must trust the new ``ca.crt``. Requires ``--yes``.

The CA private key lives only in the ``tls-ca`` volume (mounted into this one-shot container). The server key and
certificate go to the ``tls-data`` volume, owned by the nginx user (uid 101), mode 0400. Only ``ca.crt`` is exported
to the host (``./olh up`` writes it to ``.tls/<project>/ca.crt``).

ECDSA P-256 keys throughout: small, fast, accepted by every modern client.
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import os
import sys
from dataclasses import dataclass
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

CA_KEY = "ca.key"
CA_CERT = "ca.crt"
SERVER_KEY = "server.key"
SERVER_CERT = "server.crt"
CA_VALID_DAYS = 3650
SERVER_VALID_DAYS = 365
RENEW_BEFORE = dt.timedelta(days=30)
DEFAULT_HOSTS = "localhost,127.0.0.1,web"


@dataclass(frozen=True)
class Material:
    ca_key: ec.EllipticCurvePrivateKey
    ca_cert: x509.Certificate


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def parse_hosts(value: str) -> list[str]:
    hosts = [h.strip().lower() for h in value.split(",") if h.strip()]
    if not hosts:
        raise ValueError("OLH_TLS_HOSTS must name at least one host")
    for h in hosts:
        if len(h) > 253 or not all(c.isalnum() or c in "-." for c in h):
            raise ValueError(f"invalid host name in OLH_TLS_HOSTS: {h!r}")
    return sorted(set(hosts))


def _san(hosts: list[str]) -> x509.SubjectAlternativeName:
    names: list[x509.GeneralName] = []
    for h in hosts:
        try:
            names.append(x509.IPAddress(ipaddress.ip_address(h)))
        except ValueError:
            names.append(x509.DNSName(h))
    return x509.SubjectAlternativeName(names)


def _write(path: Path, data: bytes, mode: int) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def create_ca(ca_dir: Path) -> Material:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "OpenLakehouse local CA"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "OpenLakehouse"),
        ]
    )
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=CA_VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    ca_dir.mkdir(parents=True, exist_ok=True)
    _write(
        ca_dir / CA_KEY,
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        0o600,
    )
    _write(ca_dir / CA_CERT, cert.public_bytes(serialization.Encoding.PEM), 0o644)
    return Material(key, cert)


def load_ca(ca_dir: Path) -> Material:
    key = serialization.load_pem_private_key((ca_dir / CA_KEY).read_bytes(), password=None)
    cert = x509.load_pem_x509_certificate((ca_dir / CA_CERT).read_bytes())
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise ValueError("CA key must be an EC key")
    return Material(key, cert)


def issue_server(ca: Material, out_dir: Path, hosts: list[str], web_uid: int) -> x509.Certificate:
    key = ec.generate_private_key(ec.SECP256R1())
    now = _now()
    cert = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])]))
        .issuer_name(ca.ca_cert.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=SERVER_VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(_san(hosts), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca.ca_key.public_key()), critical=False)
        .sign(ca.ca_key, hashes.SHA256())
    )
    out_dir.mkdir(parents=True, exist_ok=True)
    _write(
        out_dir / SERVER_KEY,
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()),
        0o400,
    )
    if os.geteuid() == 0:  # the one-shot runs as root; nginx (uid 101) must read the key
        os.chown(out_dir / SERVER_KEY, web_uid, web_uid)
    _write(out_dir / SERVER_CERT, cert.public_bytes(serialization.Encoding.PEM), 0o444)
    _write(out_dir / CA_CERT, ca.ca_cert.public_bytes(serialization.Encoding.PEM), 0o444)
    return cert


def _san_values(san: x509.SubjectAlternativeName) -> list[str]:
    return sorted(str(n.value) for n in san)


def server_needs_issue(out_dir: Path, hosts: list[str]) -> bool:
    path = out_dir / SERVER_CERT
    if not path.exists() or not (out_dir / SERVER_KEY).exists():
        return True
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    try:
        have = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return True
    if _san_values(have) != _san_values(_san(hosts)):
        return True
    return cert.not_valid_after_utc - _now() < RENEW_BEFORE


def describe(cert: x509.Certificate) -> str:
    return f"subject={cert.subject.rfc4514_string()} not_after={cert.not_valid_after_utc.isoformat()}"


def ensure(ca_dir: Path, out_dir: Path, hosts: list[str], web_uid: int, force_server: bool = False) -> str:
    ca_path = ca_dir / CA_CERT
    if (ca_dir / CA_KEY).exists() and ca_path.exists():
        ca = load_ca(ca_dir)
        state = "CA kept"
    else:
        ca = create_ca(ca_dir)
        state = "CA created"
    if force_server or server_needs_issue(out_dir, hosts):
        cert = issue_server(ca, out_dir, hosts, web_uid)
        return f"{state}; server certificate issued ({describe(cert)}; SANs {','.join(hosts)})"
    kept = x509.load_pem_x509_certificate((out_dir / SERVER_CERT).read_bytes())
    return f"{state}; server certificate kept ({describe(kept)})"


def rotate(ca_dir: Path, out_dir: Path, hosts: list[str], web_uid: int) -> str:
    return ensure(ca_dir, out_dir, hosts, web_uid, force_server=True)


def new_ca(ca_dir: Path, out_dir: Path, hosts: list[str], web_uid: int) -> str:
    for name in (CA_KEY, CA_CERT):
        (ca_dir / name).unlink(missing_ok=True)
    ca = create_ca(ca_dir)
    cert = issue_server(ca, out_dir, hosts, web_uid)
    return f"new CA created; server certificate issued ({describe(cert)})"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="openlakehouse.ops.tls")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("ensure", "rotate", "new-ca"):
        s = sub.add_parser(name)
        s.add_argument("--ca-dir", type=Path, default=Path("/tls-ca"))
        s.add_argument("--out-dir", type=Path, default=Path("/tls"))
        s.add_argument("--hosts", default=os.environ.get("OLH_TLS_HOSTS", DEFAULT_HOSTS))
        s.add_argument("--web-uid", type=int, default=int(os.environ.get("OLH_TLS_WEB_UID", "101")))
        if name == "new-ca":
            s.add_argument("--yes", action="store_true", help="confirm replacing the CA")
    args = p.parse_args(argv)
    hosts = parse_hosts(args.hosts)
    if args.cmd == "new-ca":
        if not args.yes:
            print("new-ca replaces the CA: every client must trust the new ca.crt. Re-run with --yes.", file=sys.stderr)
            return 2
        print(new_ca(args.ca_dir, args.out_dir, hosts, args.web_uid))
    elif args.cmd == "rotate":
        print(rotate(args.ca_dir, args.out_dir, hosts, args.web_uid))
    else:
        print(ensure(args.ca_dir, args.out_dir, hosts, args.web_uid))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
