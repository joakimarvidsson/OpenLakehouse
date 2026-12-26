"""Landing zone: ``s3://<warehouse bucket>/landing/`` holds files uploaded for ingestion (ADR-0016).

The landing prefix is outside ``warehouse/`` (where Iceberg tables live), so files there are never
mistaken for table data and catalog-vended credentials never cover them. Only the control plane
(platform S3 credentials) reads and writes it; users reach it through the engineer-only upload API
and the ``ingest_file`` pipeline.
"""

from __future__ import annotations

import posixpath
import re

from pyarrow import fs

from .config import get_settings

PREFIX = "landing"
ALLOWED_EXT = (".csv", ".json", ".jsonl", ".ndjson", ".parquet")
DOCUMENT_EXT = (".pdf", ".docx", ".pptx", ".html", ".htm", ".md", ".txt")
DOCUMENT_EXT += (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp")  # read as passages (ADR-0100)
_SEGMENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,127}$")


class LandingPathError(ValueError):
    pass


def platform_s3() -> fs.S3FileSystem:
    s = get_settings()
    scheme, host = s.s3_endpoint.split("://", 1)
    return fs.S3FileSystem(
        access_key=s.s3_root_user,
        secret_key=s.s3_root_password.get_secret_value(),
        endpoint_override=host,
        scheme=scheme,
        region=s.s3_region,
        force_virtual_addressing=False,
    )


def sanitize_filename(name: str) -> str:
    """Reduce an uploaded file name to a safe single path segment with an allowed extension."""
    base = posixpath.basename(name.replace("\\", "/")).strip()
    base = re.sub(r"[^A-Za-z0-9._\-]+", "_", base).lstrip("._-")[:128]
    if not base or not base.lower().endswith(ALLOWED_EXT + DOCUMENT_EXT):
        raise LandingPathError(f"file name must end with one of {list(ALLOWED_EXT + DOCUMENT_EXT)}")
    return base


def landing_key(path: str, *, allow_glob: bool = False) -> str:
    """Validate a path inside the landing zone (``landing/a/b.csv``) and return ``bucket/landing/...``."""
    p = path.strip().lstrip("/")
    if p.startswith(f"{PREFIX}/"):
        p = p[len(PREFIX) + 1 :]
    segments = p.split("/")
    if not p or len(segments) > 8:
        raise LandingPathError("path must be landing/<folder>/<file> (at most 8 levels)")
    for i, seg in enumerate(segments):
        last = i == len(segments) - 1
        check = seg.replace("*", "x") if (allow_glob and last) else seg
        if seg in (".", "..") or not _SEGMENT.match(check):
            raise LandingPathError(f"invalid path segment {seg!r}")
    return f"{get_settings().warehouse_bucket}/{PREFIX}/{p}"


def folder_key(folder: str) -> str:
    folder = folder.strip().strip("/")
    if folder.startswith(f"{PREFIX}/") or folder == PREFIX:
        folder = folder[len(PREFIX) :].strip("/")
    if not folder:
        return f"{get_settings().warehouse_bucket}/{PREFIX}"
    for seg in folder.split("/"):
        if seg in (".", "..") or not _SEGMENT.match(seg):
            raise LandingPathError(f"invalid folder segment {seg!r}")
    return f"{get_settings().warehouse_bucket}/{PREFIX}/{folder}"
