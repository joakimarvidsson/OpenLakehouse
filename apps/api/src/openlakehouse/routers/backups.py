"""Platform backup archives (ADR-0024): list and download, administrators only.

Runs happen through the ``platform_backup`` pipeline (``POST /api/pipelines/platform_backup/runs``, engineers, or a
schedule). Archives are encrypted; downloading one is audited and gives no access to the platform itself.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from .. import backup as bk
from ..db import get_db
from ..security import Admin, audit

router = APIRouter(tags=["backups"])


@router.get("/backups")
def list_backups(p: Admin) -> list[dict[str, Any]]:
    return bk.list_backups()


@router.get("/backups/{name}")
def download_backup(name: str, p: Admin, db: Annotated[Session, Depends(get_db)]) -> FileResponse:
    if not bk.valid_name(name):
        raise HTTPException(404, "Backup not found")
    path = bk.backup_dir() / name
    if not path.is_file():
        raise HTTPException(404, "Backup not found")
    audit("backup.download", "allowed", p.username, name, db=db)
    return FileResponse(path, media_type="application/octet-stream", filename=name)
