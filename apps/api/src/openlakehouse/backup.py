"""Scheduled, encrypted platform backups (M6 part 1, ADR-0024).

The built-in ``platform_backup`` pipeline is what backups run as. The scheduler (or ``POST /api/pipelines/
platform_backup/runs``) starts it, so every backup is a recorded run with step logs, and failed runs use the normal
retry policy. ``scripts/backup.sh`` starts the same pipeline on the running platform and downloads the archive.

Steps (each step's output lives in ``<backup dir>/.work/<run id>/`` until the archive is written):

1. ``dump_databases``: ``pg_dump -Fc`` of the ``openlakehouse``, ``polaris`` and (when it exists) ``mlflow`` databases.
2. ``copy_objects``: the warehouse bucket (Iceberg data and metadata, MLflow artefacts), with a checksum manifest.
3. ``copy_notebooks``: the notebook files, read through the notebook agent's ``/archive`` (the API never mounts the
   notebooks volume, ADR-0019).
4. ``write_archive``: ``olh-<UTC timestamp>.tar.gz.enc``, streamed through AES-256-GCM so no plaintext archive is
   written. The layout matches what ``scripts/restore.sh`` expects (one top-level directory with ``db/``,
   ``objects/``, ``notebooks.tar`` (gzip, as the notebook agent returns it)
   and ``backup.json``). A plain-text sidecar ``.meta.json`` records the run and the
   size; it holds no secrets. Old archives beyond ``OLH_BACKUP_RETENTION`` are removed.

Secrets: the archive is encrypted with ``OLH_BACKUP_KEY`` (32 random bytes, urlsafe base64, in the env file). The
database dumps contain credentials (for example the Polaris root principal), so they are never kept in plain form
after the run: the staging directory is deleted at the end of ``write_archive`` and cleared at the start of the next
run. Keep the env file (and its ``OLH_BACKUP_KEY``) separate from the backups: without the key the archive cannot be
read.

Format ``OLHBK1``: magic, 8 random bytes; then frames ``flag (C|F) | len (4 bytes) | AES-GCM(ciphertext+tag)`` of
1 MiB plaintext each. Nonce = prefix || frame counter; the flag is authenticated, so a truncated or reordered archive
fails to decrypt.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy.engine import make_url

from .config import get_settings
from .pipelines.base import Pipeline, Step, StepContext, StepOutcome

MAGIC = b"OLHBK1\n"
CHUNK = 1 << 20
TAG_LEN = 16
ARCHIVE_RE = re.compile(r"olh-\d{8}T\d{6}Z\.tar\.gz\.enc")
DATABASES = ("openlakehouse", "polaris", "mlflow")  # mlflow only when the MLflow service has been started


class BackupError(RuntimeError):
    """A backup could not be taken or read; nothing usable was written."""


# ------------------------------------------------------------------ encryption


def _decode_key(raw: str | None) -> bytes:
    if not raw:
        raise BackupError("OLH_BACKUP_KEY is not set: backups are refused without an encryption key")
    try:
        key = base64.urlsafe_b64decode(raw.encode("ascii"))
    except (binascii.Error, UnicodeEncodeError):
        raise BackupError("OLH_BACKUP_KEY must be urlsafe base64 of 32 random bytes") from None
    if len(key) != 32:
        raise BackupError("OLH_BACKUP_KEY must decode to 32 bytes")
    return key


class ArchiveEncryptor:
    """Write-only stream: plaintext in, ``OLHBK1`` frames out."""

    def __init__(self, out: BinaryIO, key: bytes) -> None:
        self._out = out
        self._aead = AESGCM(key)
        self._prefix = os.urandom(8)
        self._counter = 0
        self._buf = bytearray()
        self._closed = False
        out.write(MAGIC + self._prefix)

    def write(self, data: bytes) -> int:
        self._buf.extend(data)
        while len(self._buf) > CHUNK:
            self._frame(bytes(self._buf[:CHUNK]), final=False)
            del self._buf[:CHUNK]
        return len(data)

    def flush(self) -> None:  # tarfile calls flush on the stream
        return None

    def close(self) -> None:
        if not self._closed:
            self._frame(bytes(self._buf), final=True)
            self._buf.clear()
            self._closed = True

    def _frame(self, plain: bytes, final: bool) -> None:
        flag = b"F" if final else b"C"
        nonce = self._prefix + self._counter.to_bytes(4, "big")
        ct = self._aead.encrypt(nonce, plain, flag)
        self._out.write(flag + len(ct).to_bytes(4, "big") + ct)
        self._counter += 1


def decrypt_stream(src: BinaryIO, dst: BinaryIO, key: bytes) -> None:
    if src.read(len(MAGIC)) != MAGIC:
        raise BackupError("not an OpenLakehouse backup archive")
    prefix = src.read(8)
    if len(prefix) != 8:
        raise BackupError("truncated backup archive")
    aead, counter = AESGCM(key), 0
    while True:
        head = src.read(5)
        if len(head) != 5:
            raise BackupError("truncated backup archive")
        flag, length = head[:1], int.from_bytes(head[1:], "big")
        if flag not in (b"C", b"F") or length > CHUNK + TAG_LEN:
            raise BackupError("corrupt backup archive")
        ct = src.read(length)
        if len(ct) != length:
            raise BackupError("truncated backup archive")
        try:
            plain = aead.decrypt(prefix + counter.to_bytes(4, "big"), ct, flag)
        except InvalidTag:
            raise BackupError("wrong OLH_BACKUP_KEY, or the archive is corrupt") from None
        dst.write(plain)
        counter += 1
        if flag == b"F":
            if src.read(1):
                raise BackupError("data after the final frame")
            return


def decrypt_file(src: Path, dst: Path, key: bytes) -> None:
    with src.open("rb") as i, dst.open("wb") as o:
        decrypt_stream(i, o, key)


# ------------------------------------------------------------------ paths


def backup_dir() -> Path:
    s = get_settings()
    return s.backup_dir or (s.data_dir / "backups")


def valid_name(name: str) -> bool:
    return ARCHIVE_RE.fullmatch(name) is not None


def archive_path(name: str) -> Path:
    if not valid_name(name):
        raise BackupError("invalid backup name")
    return backup_dir() / name


def list_backups() -> list[dict[str, Any]]:
    root = backup_dir()
    if not root.is_dir():
        return []
    out = []
    for meta in sorted(root.glob("olh-*.meta.json"), reverse=True):
        try:
            item = json.loads(meta.read_text())
        except (OSError, ValueError):
            continue
        archive = root / item.get("name", "")
        if valid_name(item.get("name", "")) and archive.is_file():
            item["size_bytes"] = archive.stat().st_size
            out.append(item)
    return out


def _work_dir(run_id: str) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", run_id or ""):
        raise BackupError("unexpected run id")
    return backup_dir() / ".work" / run_id


def _clear_stale_work() -> None:
    shutil.rmtree(backup_dir() / ".work", ignore_errors=True)


def _mkdir_private(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)


# ------------------------------------------------------------------ steps


def _existing_databases() -> list[str]:
    from sqlalchemy import text

    from .db import session_scope

    with session_scope() as db:
        present = {r[0] for r in db.execute(text("SELECT datname FROM pg_database")).all()}
    return [d for d in DATABASES if d in present]


PG_CLIENT_DIR = Path(os.environ.get("OLH_PG_CLIENT_DIR", "/opt/pg17"))


def _pg_dump_command() -> tuple[str, dict[str, str]]:
    """pg_dump 17 bundled in the API image (Dockerfile stage pgclient); falls back to the PATH elsewhere."""
    bundled = PG_CLIENT_DIR / "bin" / "pg_dump"
    if bundled.exists():
        return str(bundled), {"LD_LIBRARY_PATH": str(PG_CLIENT_DIR / "lib")}
    return "pg_dump", {}


def _pg_dump(database: str, out: Path) -> None:
    url = make_url(get_settings().database_url)
    if url.get_backend_name() != "postgresql":
        raise BackupError("platform backups need the PostgreSQL control-plane database")
    binary, lib_env = _pg_dump_command()
    env = {"PATH": os.environ.get("PATH", ""), "PGPASSWORD": url.password or "", **lib_env}
    cmd = [
        binary,
        "--no-password",
        "--format=custom",
        "--host",
        url.host or "localhost",
        "--port",
        str(url.port or 5432),
        "--username",
        url.username or "olh",
        "--dbname",
        database,
    ]
    with out.open("wb") as f:
        proc = subprocess.run(cmd, stdout=f, stderr=subprocess.PIPE, env=env, timeout=3600, check=False)  # noqa: S603
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace")[-600:]
        raise BackupError(f"pg_dump of {database} failed (exit {proc.returncode}): {tail}")


def _dump_databases(ctx: StepContext) -> StepOutcome:
    _clear_stale_work()
    work = _work_dir(ctx.run_id)
    _mkdir_private(work / "db")
    names = _existing_databases()
    if "openlakehouse" not in names or "polaris" not in names:
        raise BackupError(f"expected databases missing; found {names}")
    for name in names:
        _pg_dump(name, work / "db" / f"{name}.dump")
        ctx.log(f"dumped database {name} ({(work / 'db' / f'{name}.dump').stat().st_size} bytes)")
    return StepOutcome(rows_in=len(names), message=f"{len(names)} database(s): {', '.join(names)}")


def _copy_objects(ctx: StepContext) -> StepOutcome:
    from .ops import objects

    s = get_settings()
    dest = _work_dir(ctx.run_id) / "objects"
    _mkdir_private(dest)
    res = objects.backup(dest, s.warehouse_bucket)
    ctx.log(f"copied {res['objects']} object(s), {res['bytes']} bytes from bucket {s.warehouse_bucket}")
    return StepOutcome(rows_in=res["objects"], message=f"{res['objects']} object(s)")


def _copy_notebooks(ctx: StepContext) -> StepOutcome:
    s = get_settings()
    out = _work_dir(ctx.run_id) / "notebooks.tar"
    if not s.notebooks_agent_url:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz"):
            pass
        out.write_bytes(buf.getvalue())
        ctx.log("notebooks are not configured in this deployment: empty notebook archive")
        return StepOutcome(rows_in=0, message="notebooks not configured")
    try:
        with httpx.stream("GET", f"{s.notebooks_agent_url.rstrip('/')}/archive", timeout=300) as r:
            r.raise_for_status()
            with out.open("wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
    except httpx.HTTPError as e:
        raise BackupError(f"notebook agent did not return its archive: {type(e).__name__}") from None
    with tarfile.open(out) as t:
        n = len([m for m in t.getmembers() if m.isfile()])
    ctx.log(f"copied {n} notebook file(s)")
    return StepOutcome(rows_in=n, message=f"{n} notebook file(s)")


def _write_archive(ctx: StepContext) -> StepOutcome:
    s = get_settings()
    key = _decode_key(s.backup_key.get_secret_value() if s.backup_key else None)
    work = _work_dir(ctx.run_id)
    if not (work / "db").is_dir() or not (work / "objects").is_dir():
        raise BackupError("staging directory incomplete: earlier steps did not finish")
    root = backup_dir()
    ts = datetime.now(UTC)
    stamp = ts.strftime("%Y%m%dT%H%M%SZ")
    top = f"olh-{stamp}"
    name = f"{top}.tar.gz.enc"
    dbs = sorted(p.stem for p in (work / "db").glob("*.dump"))
    manifest = {
        "format": "olh-backup-1",
        "created_at": ts.isoformat(),
        "run_id": ctx.run_id,
        "olh_version": get_settings().version,
        "warehouse_bucket": get_settings().warehouse_bucket,
        "databases": dbs,
        "encryption": "AES-256-GCM, 1 MiB frames",
    }
    manifest_path = work / "backup.json"
    manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True))
    partial, final = root / f"{name}.partial", root / name
    with partial.open("wb") as raw:
        enc = ArchiveEncryptor(raw, key)
        with tarfile.open(fileobj=enc, mode="w|gz") as tar:
            tar.add(manifest_path, arcname=f"{top}/backup.json")
            tar.add(work / "db", arcname=f"{top}/db")
            tar.add(work / "objects", arcname=f"{top}/objects")
            if (work / "notebooks.tar").exists():
                tar.add(work / "notebooks.tar", arcname=f"{top}/notebooks.tar")
        enc.close()
    os.replace(partial, final)
    os.chmod(final, 0o600)
    digest = hashlib.sha256()
    with final.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    meta = {
        "name": name,
        "run_id": ctx.run_id,
        "created_at": ts.isoformat(),
        "sha256": digest.hexdigest(),
        "databases": dbs,
        "olh_version": get_settings().version,
    }
    (root / f"{top}.meta.json").write_text(json.dumps(meta, indent=1, sort_keys=True))
    shutil.rmtree(backup_dir() / ".work", ignore_errors=True)  # plaintext staging is removed on success
    removed = _apply_retention()
    size = final.stat().st_size
    ctx.log(f"archive {name} written ({size} bytes); {removed} older archive(s) removed by retention")
    return StepOutcome(rows_out=size, message=name)


def _apply_retention() -> int:
    keep = max(1, get_settings().backup_retention)
    names = sorted((p.name for p in backup_dir().glob("olh-*.tar.gz.enc") if valid_name(p.name)), reverse=True)
    removed = 0
    for old in names[keep:]:
        (backup_dir() / old).unlink(missing_ok=True)
        (backup_dir() / old.replace(".tar.gz.enc", ".meta.json")).unlink(missing_ok=True)
        removed += 1
    return removed


def _validate(params: dict[str, Any]) -> None:
    if params:
        raise ValueError("platform_backup takes no parameters")


pipeline = Pipeline(
    name="platform_backup",
    title="Platform backup",
    description="Encrypted backup of the control-plane, catalog and MLflow databases, the warehouse bucket and the "
    "notebook files (ADR-0024). Schedule it for regular backups; failed runs are retried by the scheduler. Archives "
    "are downloadable by administrators only.",
    domain="platform",
    steps=[
        Step(name="dump_databases", description="pg_dump -Fc of the platform databases", fn=_dump_databases),
        Step(name="copy_objects", description="Copy the warehouse bucket with a checksum manifest", fn=_copy_objects),
        Step(name="copy_notebooks", description="Copy notebook files through the notebook agent", fn=_copy_notebooks),
        Step(name="write_archive", description="Encrypt and write the archive; apply retention", fn=_write_archive),
    ],
    params=[],
    validate=_validate,
)


# ------------------------------------------------------------------ CLI (restore helper)


def _cli(argv: list[str]) -> int:
    if len(argv) != 3 or argv[0] != "decrypt":
        print("usage: python -m openlakehouse.backup decrypt <archive.enc> <archive.tar.gz>", file=sys.stderr)
        return 2
    try:
        key = _decode_key(os.environ.get("OLH_BACKUP_KEY"))
        decrypt_file(Path(argv[1]), Path(argv[2]), key)
    except BackupError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
