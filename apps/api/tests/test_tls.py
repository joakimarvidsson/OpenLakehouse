"""Local CA and server certificate for the TLS front door (ADR-0024)."""

from __future__ import annotations

import datetime as dt
import stat

import pytest
from cryptography import x509
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID
from openlakehouse.ops import tls


def _load(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def test_ensure_creates_ca_and_a_server_certificate_that_chains_to_it(tmp_path):
    ca_dir, out = tmp_path / "ca", tmp_path / "out"
    msg = tls.ensure(ca_dir, out, ["localhost", "127.0.0.1", "web"], web_uid=101)
    assert "CA created" in msg and "server certificate issued" in msg

    ca, leaf = _load(ca_dir / "ca.crt"), _load(out / "server.crt")
    assert leaf.issuer == ca.subject
    assert leaf.verify_directly_issued_by(ca) is None  # signature check; raises if not signed by the CA
    bc = ca.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert bc.ca is True
    eku = leaf.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert ExtendedKeyUsageOID.SERVER_AUTH in eku
    assert leaf.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is False
    names = {str(n.value) for n in leaf.extensions.get_extension_for_class(x509.SubjectAlternativeName).value}
    assert names == {"localhost", "127.0.0.1", "web"}
    assert (leaf.not_valid_after_utc - leaf.not_valid_before_utc).days <= 398


def test_key_material_permissions_and_no_ca_key_in_the_output_dir(tmp_path):
    ca_dir, out = tmp_path / "ca", tmp_path / "out"
    tls.ensure(ca_dir, out, ["web"], web_uid=101)
    assert stat.S_IMODE((ca_dir / "ca.key").stat().st_mode) == 0o600
    assert stat.S_IMODE((out / "server.key").stat().st_mode) == 0o400
    assert not (out / "ca.key").exists()
    assert isinstance(tls.load_ca(ca_dir).ca_key, ec.EllipticCurvePrivateKey), "CA key is an EC P-256 key"


def test_second_run_keeps_the_ca_and_the_certificate(tmp_path):
    ca_dir, out = tmp_path / "ca", tmp_path / "out"
    tls.ensure(ca_dir, out, ["web"], web_uid=101)
    ca_before = (ca_dir / "ca.crt").read_bytes()
    leaf_before = (out / "server.crt").read_bytes()
    msg = tls.ensure(ca_dir, out, ["web"], web_uid=101)
    assert "CA kept" in msg and "server certificate kept" in msg
    assert (ca_dir / "ca.crt").read_bytes() == ca_before
    assert (out / "server.crt").read_bytes() == leaf_before


def test_changed_host_list_reissues_the_server_certificate_only(tmp_path):
    ca_dir, out = tmp_path / "ca", tmp_path / "out"
    tls.ensure(ca_dir, out, ["web"], web_uid=101)
    ca_before = (ca_dir / "ca.crt").read_bytes()
    msg = tls.ensure(ca_dir, out, ["web", "olh.example.org"], web_uid=101)
    assert "server certificate issued" in msg
    assert (ca_dir / "ca.crt").read_bytes() == ca_before
    names = {
        str(n.value)
        for n in _load(out / "server.crt").extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    }
    assert "olh.example.org" in names


def test_certificate_near_expiry_is_renewed(tmp_path, monkeypatch):
    ca_dir, out = tmp_path / "ca", tmp_path / "out"
    tls.ensure(ca_dir, out, ["web"], web_uid=101)
    far_future = dt.datetime.now(dt.UTC) + dt.timedelta(days=tls.SERVER_VALID_DAYS - 5)
    monkeypatch.setattr(tls, "_now", lambda: far_future)
    assert tls.server_needs_issue(out, ["web"]) is True


def test_rotate_reissues_from_the_same_ca(tmp_path):
    ca_dir, out = tmp_path / "ca", tmp_path / "out"
    tls.ensure(ca_dir, out, ["web"], web_uid=101)
    old = _load(out / "server.crt").serial_number
    ca_before = (ca_dir / "ca.crt").read_bytes()
    tls.rotate(ca_dir, out, ["web"], web_uid=101)
    assert _load(out / "server.crt").serial_number != old
    assert (ca_dir / "ca.crt").read_bytes() == ca_before
    assert _load(out / "server.crt").verify_directly_issued_by(_load(ca_dir / "ca.crt")) is None


def test_new_ca_needs_explicit_confirmation(tmp_path, capsys):
    rc = tls.main(["new-ca", "--ca-dir", str(tmp_path / "ca"), "--out-dir", str(tmp_path / "out"), "--hosts", "web"])
    assert rc == 2
    assert not (tmp_path / "ca" / "ca.crt").exists()
    rc = tls.main(
        ["new-ca", "--ca-dir", str(tmp_path / "ca"), "--out-dir", str(tmp_path / "out"), "--hosts", "web", "--yes"]
    )
    assert rc == 0 and (tmp_path / "ca" / "ca.crt").exists()


@pytest.mark.parametrize("bad", ["", " , ", "bad host", "a/b", "x" * 300])
def test_invalid_host_lists_are_refused(bad):
    with pytest.raises(ValueError):
        tls.parse_hosts(bad)


def test_host_list_is_normalised():
    assert tls.parse_hosts("Web, localhost ,127.0.0.1,web") == ["127.0.0.1", "localhost", "web"]
