"""Notebooks (ADR-0019): project → directory mapping and the client of the notebook agent.

The control plane never mounts the notebooks volume. Notebook code runs in the notebook container and can
write to that volume, so the files are handled there (by the agent) and the API only enforces roles,
validates names and forwards requests.
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import Project

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
COOKIE = "olh_nb"
COOKIE_PATH = "/notebooks"


def check_name(name: str) -> str:
    if not NAME_RE.fullmatch(name or ""):
        raise HTTPException(422, "Invalid notebook name: use 1-64 of A-Z a-z 0-9 _ - (starting with a letter or digit)")
    return name


def project_dir(proj: Project) -> str:
    """Directory of a project's notebooks: the project name when it is a safe path segment, else its id."""
    return proj.name if NAME_RE.fullmatch(proj.name) else f"project-{proj.id}"


def resolve_project(db: Session, ref: str) -> Project:
    proj = db.get(Project, ref) or db.scalar(select(Project).where(Project.name == ref))
    if proj is None:
        raise HTTPException(404, "Project not found")
    return proj


class AgentClient:
    def __init__(self, timeout: float = 15.0) -> None:
        url = get_settings().notebooks_agent_url
        if not url:
            raise HTTPException(503, "Notebooks are not configured in this deployment (OLH_NOTEBOOKS_AGENT_URL)")
        self.base = url.rstrip("/")
        self.timeout = timeout

    def request(self, method: str, path: str, timeout: float | None = None, **kw: Any) -> Any:
        try:
            r = httpx.request(method, f"{self.base}{path}", timeout=timeout or self.timeout, **kw)
        except httpx.HTTPError as e:
            raise HTTPException(503, f"Notebook server unavailable: {type(e).__name__}") from None
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            status = r.status_code if r.status_code in (404, 409, 422, 429) else 502
            raise HTTPException(status, str(detail)[:2000])
        return r.json() if r.content else None


def agent_health() -> dict[str, Any]:
    s = get_settings()
    out: dict[str, Any] = {"configured": bool(s.notebooks_agent_url), "reachable": None, "error": None}
    if not s.notebooks_agent_url:
        return out
    try:
        r = httpx.get(f"{s.notebooks_agent_url.rstrip('/')}/health", timeout=3)
        out["reachable"] = r.status_code == 200
        if r.status_code != 200:
            out["error"] = f"HTTP {r.status_code}"
    except httpx.HTTPError as e:
        out["reachable"], out["error"] = False, f"{type(e).__name__}: {e}"[:300]
    return out
