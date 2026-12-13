"""Platform backups (ADR-0024): encryption format, pipeline steps with stubs, retention, admin-only downloads."""

from __future__ import annotations

import base64
import io
import json
import os
import tarfile
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openlakehouse import backup as bk

KEY = os.urandom(32)
KEY_B64 = base64.urlsafe_b64encode(KEY).decode()


@pytest.fixture
def cfg(control_db, tmp_path, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_BACKUP_KEY", KEY_B64)
    monkeypatch.setenv("OLH_BACKUP_DIR", str(tmp_path / "backups"))
    monkeypatch.setenv("OLH_BACKUP_RETENTION", "2")
    get_settings.cache_clear()
    yield tmp_path
    get_settings.cache_clear()


class _Ctx:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.params: dict = {}
        self.lines: list[str] = []

    def log(self, message: str, level: str = "INFO") -> None:
        self.lines.append(f"{level} {message}")


def _enc(data: bytes, key: bytes = KEY) -> bytes:
    out = io.BytesIO()
    enc = bk.ArchiveEncryptor(out, key)
    enc.write(data)
    enc.close()
    return out.getvalue()


def _dec(blob: bytes, key: bytes = KEY) -> bytes:
    out = io.BytesIO()
    bk.decrypt_stream(io.BytesIO(blob), out, key)
    return out.getvalue()


# ------------------------------------------------------------------ format


@pytest.mark.parametrize("size", [0, 1, bk.CHUNK - 1, bk.CHUNK, bk.CHUNK + 1, 3 * bk.CHUNK + 17])
def test_encryption_round_trips_across_frame_boundaries(size):
    data = os.urandom(size)
    blob = _enc(data)
    assert blob.startswith(bk.MAGIC)
    assert _dec(blob) == data


def test_plaintext_is_not_visible_in_the_ciphertext():
    marker = b"POSTGRES-DUMP-SECRET-MARKER" * 100
    assert marker not in _enc(marker)


def test_wrong_key_is_refused():
    blob = _enc(b"hello")
    with pytest.raises(bk.BackupError, match="wrong OLH_BACKUP_KEY"):
        _dec(blob, key=os.urandom(32))


def test_any_flipped_byte_is_detected():
    blob = bytearray(_enc(os.urandom(3000)))
    blob[-5] ^= 0x01
    with pytest.raises(bk.BackupError):
        _dec(bytes(blob))


def test_truncation_is_detected():
    blob = _enc(os.urandom(bk.CHUNK + 500))
    for cut in (len(blob) - 1, len(blob) // 2, len(bk.MAGIC) + 4):
        with pytest.raises(bk.BackupError):
            _dec(blob[:cut])


def test_appended_data_after_the_final_frame_is_refused():
    with pytest.raises(bk.BackupError, match="after the final frame"):
        _dec(_enc(b"abc") + b"garbage")


def test_frame_reordering_fails_authentication():
    data = os.urandom(2 * bk.CHUNK + 10)
    blob = _enc(data)
    head = len(bk.MAGIC) + 8
    frames = []
    pos = head
    while pos < len(blob):
        n = int.from_bytes(blob[pos + 1 : pos + 5], "big")
        frames.append(blob[pos : pos + 5 + n])
        pos += 5 + n
    swapped = blob[:head] + frames[1] + frames[0] + b"".join(frames[2:])
    with pytest.raises(bk.BackupError):
        _dec(swapped)


def test_not_a_backup_is_refused():
    with pytest.raises(bk.BackupError, match="not an OpenLakehouse backup"):
        _dec(b"PK\x03\x04 some zip file")


@pytest.mark.parametrize("raw", [None, "", "not base64!!", base64.urlsafe_b64encode(b"short").decode()])
def test_backup_key_must_be_set_and_well_formed(raw):
    with pytest.raises(bk.BackupError):
        bk._decode_key(raw)


def test_backup_key_round_trip():
    assert bk._decode_key(KEY_B64) == KEY


# ------------------------------------------------------------------ pipeline


def test_pipeline_is_registered_with_the_four_steps_and_no_parameters():
    p = bk.pipeline
    assert p.name == "platform_backup"
    assert [s.name for s in p.steps] == ["dump_databases", "copy_objects", "copy_notebooks", "write_archive"]
    assert p.resolve_params({}) == {}
    with pytest.raises(ValueError):
        p.resolve_params({"anything": 1})


def _stub_steps(cfg, monkeypatch, dumps: dict[str, bytes]):
    from openlakehouse.config import get_settings
    from openlakehouse.ops import objects

    monkeypatch.setattr(bk, "_existing_databases", lambda: list(dumps))
    monkeypatch.setattr(bk, "_pg_dump", lambda name, out: out.write_bytes(dumps[name]))

    def fake_objects_backup(dest: Path, bucket: str) -> dict:
        (dest / bucket).mkdir(parents=True, exist_ok=True)
        (dest / bucket / "data.parquet").write_bytes(b"PARQUET-PAYLOAD")
        (dest / f"{bucket}.manifest.json").write_text("{}")
        return {"bucket": bucket, "objects": 1, "bytes": 15}

    monkeypatch.setattr(objects, "backup", fake_objects_backup)
    monkeypatch.setenv("OLH_NOTEBOOKS_AGENT_URL", "")  # no agent: an empty notebook archive is written
    get_settings.cache_clear()


def _run_all(ctx: _Ctx) -> list:
    return [s.fn(ctx) for s in bk.pipeline.steps]


def test_full_run_writes_an_encrypted_archive_with_the_restore_layout(cfg, monkeypatch):
    dumps = {"openlakehouse": b"CONTROL-PLANE-DUMP", "polaris": b"ROOT-CREDENTIALS-IN-DUMP"}
    _stub_steps(cfg, monkeypatch, dumps)
    ctx = _Ctx(uuid.uuid4().hex)
    outcomes = _run_all(ctx)
    assert outcomes[-1].message.startswith("olh-") and outcomes[-1].message.endswith(".tar.gz.enc")

    root = cfg / "backups"
    archives = sorted(root.glob("olh-*.tar.gz.enc"))
    assert len(archives) == 1
    blob = archives[0].read_bytes()
    # Plaintext dumps and credentials are not visible in the archive file.
    assert b"ROOT-CREDENTIALS-IN-DUMP" not in blob and b"PARQUET-PAYLOAD" not in blob
    plain = _dec(blob)
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as t:
        names = sorted(t.getnames())
        top = archives[0].name.removesuffix(".tar.gz.enc")
        assert f"{top}/backup.json" in names
        assert f"{top}/db/openlakehouse.dump" in names and f"{top}/db/polaris.dump" in names
        assert f"{top}/objects/lakehouse/data.parquet" in names
        assert f"{top}/notebooks.tar" in names
        manifest = json.loads(t.extractfile(f"{top}/backup.json").read())
        assert manifest["run_id"] == ctx.run_id and manifest["databases"] == ["openlakehouse", "polaris"]
    # The staging directory with plaintext dumps is gone after a successful run.
    assert not (root / ".work").exists()
    meta = json.loads((root / f"{archives[0].name.split('.tar.gz')[0]}.meta.json").read_text())
    assert meta["run_id"] == ctx.run_id and len(meta["sha256"]) == 64
    listed = bk.list_backups()
    assert listed and listed[0]["name"] == archives[0].name and listed[0]["size_bytes"] == len(blob)


def test_write_archive_refuses_without_a_backup_key(cfg, monkeypatch):
    from openlakehouse.config import get_settings

    _stub_steps(cfg, monkeypatch, {"openlakehouse": b"x", "polaris": b"y"})
    ctx = _Ctx(uuid.uuid4().hex)
    bk.pipeline.steps[0].fn(ctx)
    bk.pipeline.steps[1].fn(ctx)
    bk.pipeline.steps[2].fn(ctx)
    monkeypatch.delenv("OLH_BACKUP_KEY")
    get_settings.cache_clear()
    with pytest.raises(bk.BackupError, match="OLH_BACKUP_KEY"):
        bk.pipeline.steps[3].fn(ctx)
    assert not list((cfg / "backups").glob("olh-*.tar.gz.enc"))


def test_failed_pg_dump_fails_the_step_without_leaking_the_password(cfg, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_DATABASE_URL", "postgresql+psycopg://olh:hunter2-secret@postgres:5432/openlakehouse")
    get_settings.cache_clear()
    monkeypatch.setattr(bk, "_existing_databases", lambda: ["openlakehouse", "polaris"])
    calls = []

    class _Done:
        returncode = 1
        stderr = b"pg_dump: error: connection refused"

    def fake_run(cmd, **kw):
        calls.append((cmd, kw))
        return _Done()

    monkeypatch.setattr(bk.subprocess, "run", fake_run)
    with pytest.raises(bk.BackupError, match="connection refused") as err:
        bk.pipeline.steps[0].fn(_Ctx(uuid.uuid4().hex))
    assert "hunter2" not in str(err.value)
    cmd, kw = calls[0]
    assert "hunter2-secret" not in " ".join(cmd)  # the password travels in PGPASSWORD, never in argv
    assert kw["env"]["PGPASSWORD"] == "hunter2-secret"
    assert "--no-password" in cmd


def test_retention_keeps_the_newest_archives(cfg, monkeypatch):
    root = cfg / "backups"
    root.mkdir(parents=True)
    names = [f"olh-2026110{d}T000000Z.tar.gz.enc" for d in range(1, 6)]
    for n in names:
        (root / n).write_bytes(b"x")
        (root / n.replace(".tar.gz.enc", ".meta.json")).write_text(json.dumps({"name": n}))
    assert bk._apply_retention() == 3
    kept = sorted(p.name for p in root.glob("olh-*.tar.gz.enc"))
    assert kept == sorted(names[-2:])
    assert not (root / names[0].replace(".tar.gz.enc", ".meta.json")).exists()


def test_archive_names_are_validated():
    assert bk.valid_name("olh-20261120T120000Z.tar.gz.enc")
    for bad in ("../olh-20261120T120000Z.tar.gz.enc", "olh-x.tar.gz.enc", "olh-20261120T120000Z.tar.gz", "a/b"):
        assert not bk.valid_name(bad)
        with pytest.raises(bk.BackupError):
            bk.archive_path(bad)


def test_notebook_copy_uses_the_agent_archive(cfg, monkeypatch):
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_NOTEBOOKS_AGENT_URL", "http://notebooks:2719")
    get_settings.cache_clear()
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w:gz") as t:
        data = b"import marimo\n"
        info = tarfile.TarInfo("research/a.py")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    seen = {}

    @contextmanager
    def fake_stream(method, url, timeout=None, **kw):
        seen["url"] = url

        class R:
            def raise_for_status(self):
                return None

            def iter_bytes(self):
                yield payload.getvalue()

        yield R()

    monkeypatch.setattr(bk.httpx, "stream", fake_stream)
    ctx = _Ctx(uuid.uuid4().hex)
    (cfg / "backups" / ".work" / ctx.run_id).mkdir(parents=True)
    out = bk.pipeline.steps[2].fn(ctx)
    assert seen["url"] == "http://notebooks:2719/archive"
    assert out.rows_in == 1
    assert (cfg / "backups" / ".work" / ctx.run_id / "notebooks.tar").exists()


def test_notebooks_archive_is_gzip_in_every_case(cfg, monkeypatch):
    """restore.sh extracts notebooks.tar with -z, so both branches of the notebook step must write gzip."""
    from openlakehouse.config import get_settings

    monkeypatch.setenv("OLH_NOTEBOOKS_AGENT_URL", "")  # no agent: the empty archive branch
    get_settings.cache_clear()
    ctx = _Ctx(uuid.uuid4().hex)
    (cfg / "backups" / ".work" / ctx.run_id).mkdir(parents=True)
    bk.pipeline.steps[2].fn(ctx)
    data = (cfg / "backups" / ".work" / ctx.run_id / "notebooks.tar").read_bytes()
    assert data[:2] == b"\x1f\x8b"
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        assert t.getmembers() == []


# ------------------------------------------------------------------ API


@pytest.fixture
def client(cfg, control_db, monkeypatch):
    from openlakehouse.db import User, session_scope
    from openlakehouse.main import create_app
    from openlakehouse.security import hash_password, issue_token

    tokens = {}
    with session_scope() as db:
        for role in ("viewer", "analyst", "engineer", "admin"):
            u = User(username=role, display_name=role, role=role, password_hash=hash_password("x" * 12))
            db.add(u)
            db.flush()
            tokens[role] = issue_token(u)[0]
        db.commit()
    root = cfg / "backups"
    root.mkdir(parents=True, exist_ok=True)
    name = "olh-20261120T100000Z.tar.gz.enc"
    (root / name).write_bytes(_enc(b"archive-bytes"))
    (root / name.replace(".tar.gz.enc", ".meta.json")).write_text(
        json.dumps({"name": name, "run_id": "a" * 32, "created_at": "2026-11-20T10:00:00+00:00"})
    )
    return {"client": TestClient(create_app(run_startup=False)), "tokens": tokens, "name": name, "root": root}


def test_only_admins_list_and_download_backups(client):
    c = client["client"]

    def h(role):
        return {"Authorization": f"Bearer {client['tokens'][role]}"}

    for role in ("viewer", "analyst", "engineer"):
        assert c.get("/api/backups", headers=h(role)).status_code == 403
        assert c.get(f"/api/backups/{client['name']}", headers=h(role)).status_code == 403
    rows = c.get("/api/backups", headers=h("admin")).json()
    assert [r["name"] for r in rows] == [client["name"]] and rows[0]["run_id"] == "a" * 32
    r = c.get(f"/api/backups/{client['name']}", headers=h("admin"))
    assert r.status_code == 200 and _dec(r.content) == b"archive-bytes"


def test_download_rejects_bad_names_and_is_audited(client):
    from openlakehouse.db import AuditEvent, session_scope

    c = client["client"]
    admin = {"Authorization": f"Bearer {client['tokens']['admin']}"}
    for bad in ("..%2Fetc%2Fpasswd", "olh-nope.tar.gz.enc", "olh-20261120T100000Z.tar.gz"):
        assert c.get(f"/api/backups/{bad}", headers=admin).status_code == 404
    assert c.get(f"/api/backups/{client['name']}", headers=admin).status_code == 200
    with session_scope() as db:
        assert db.query(AuditEvent).filter(AuditEvent.action == "backup.download").count() == 1


def test_platform_backup_is_discovered_as_a_pipeline_plugin():
    from importlib.metadata import entry_points

    eps = {e.name: e for e in entry_points(group="openlakehouse.pipelines")}
    assert "platform_backup" in eps
    assert eps["platform_backup"].load() is bk.pipeline
