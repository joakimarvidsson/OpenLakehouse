"""Landing-zone file upload for ingestion (``ingest_file``); engineer+ only."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pyarrow import fs

from ..config import get_settings
from ..landing import LandingPathError, folder_key, platform_s3, sanitize_filename
from ..security import Engineer, audit

router = APIRouter(prefix="/files", tags=["files"])

CHUNK = 1 << 20


@router.post("/landing", status_code=201)
def upload_landing(
    p: Engineer,
    file: Annotated[UploadFile, File(description="CSV, JSON, JSONL/NDJSON or Parquet file, or a document")],
    folder: Annotated[str, Form(max_length=512)] = "",
) -> dict[str, Any]:
    """Store a file under ``landing/<folder>/<sanitised name>`` in the platform bucket (overwrites)."""
    limit = get_settings().landing_max_bytes
    try:
        name = sanitize_filename(file.filename or "")
        key = f"{folder_key(folder)}/{name}"
    except LandingPathError as e:
        raise HTTPException(422, str(e)) from None
    s3 = platform_s3()
    size = 0
    too_big = False
    with s3.open_output_stream(key) as out:
        while chunk := file.file.read(CHUNK):
            size += len(chunk)
            if size > limit:
                too_big = True
                break
            out.write(chunk)
    if too_big:
        s3.delete_file(key)
        audit("files.landing.upload", "denied", p.username, key, f"exceeds {limit} bytes")
        raise HTTPException(413, f"File exceeds the {limit}-byte upload limit")
    path = key.split("/", 1)[1]
    audit("files.landing.upload", "allowed", p.username, path, f"{size} bytes")
    return {"path": path, "size": size}


@router.get("/landing")
def list_landing(p: Engineer, folder: str = "") -> list[dict[str, Any]]:
    try:
        root = folder_key(folder)
    except LandingPathError as e:
        raise HTTPException(422, str(e)) from None
    s3 = platform_s3()
    sel = fs.FileSelector(root, recursive=True, allow_not_found=True)
    out = []
    for info in s3.get_file_info(sel):
        if info.type == fs.FileType.File:
            out.append({"path": info.path.split("/", 1)[1], "size": info.size, "modified": info.mtime})
    return sorted(out, key=lambda x: x["path"])
