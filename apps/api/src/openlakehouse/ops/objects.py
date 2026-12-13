"""Copy the warehouse bucket to/from a local directory through the S3 API (backup/restore).

Usage (inside the API image, on the platform network):
    python -m openlakehouse.ops.objects backup  /backup/objects
    python -m openlakehouse.ops.objects restore /backup/objects

Iceberg data and metadata files are immutable once written, so an object copy taken *after* the
catalog database dump contains every file the dump references (as long as no snapshot expiry /
orphan-file cleanup runs concurrently).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

from pyarrow import fs


def _s3() -> fs.S3FileSystem:
    endpoint = os.environ.get("OLH_S3_ENDPOINT", "http://rustfs:9000")
    scheme, host = endpoint.split("://", 1)
    return fs.S3FileSystem(
        access_key=os.environ["OLH_S3_ROOT_USER"],
        secret_key=os.environ["OLH_S3_ROOT_PASSWORD"],
        endpoint_override=host,
        scheme=scheme,
        region=os.environ.get("OLH_S3_REGION", "us-east-1"),
        allow_bucket_creation=True,
    )


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(dest: Path, bucket: str) -> dict:
    s3 = _s3()
    files = [i for i in s3.get_file_info(fs.FileSelector(bucket, recursive=True)) if i.type == fs.FileType.File]
    manifest = {}
    for info in files:
        rel = info.path[len(bucket) + 1 :]
        target = dest / bucket / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        with s3.open_input_stream(info.path) as src, target.open("wb") as out:
            while chunk := src.read(1 << 20):
                out.write(chunk)
        manifest[rel] = {"size": info.size, "sha256": _sha256(target)}
    (dest / f"{bucket}.manifest.json").write_text(json.dumps(manifest, indent=1, sort_keys=True))
    return {"bucket": bucket, "objects": len(manifest), "bytes": sum(m["size"] for m in manifest.values())}


def restore(src: Path, bucket: str) -> dict:
    s3 = _s3()
    manifest = json.loads((src / f"{bucket}.manifest.json").read_text())
    if s3.get_file_info(bucket).type == fs.FileType.NotFound:
        s3.create_dir(bucket)
    for rel, meta in manifest.items():
        local = src / bucket / rel
        if _sha256(local) != meta["sha256"]:
            raise SystemExit(f"checksum mismatch for {rel}; backup is corrupt")
        with local.open("rb") as f, s3.open_output_stream(f"{bucket}/{rel}") as out:
            while chunk := f.read(1 << 20):
                out.write(chunk)
    return {"bucket": bucket, "objects": len(manifest)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["backup", "restore"])
    ap.add_argument("path", type=Path)
    ap.add_argument("--bucket", default=os.environ.get("OLH_WAREHOUSE_BUCKET", "lakehouse"))
    a = ap.parse_args()
    a.path.mkdir(parents=True, exist_ok=True)
    print(json.dumps(backup(a.path, a.bucket) if a.action == "backup" else restore(a.path, a.bucket)))


if __name__ == "__main__":
    main()
