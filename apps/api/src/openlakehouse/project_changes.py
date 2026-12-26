"""Connected coding agents read a project as text files and request changes to them (ADR-0090).

A request holds only the files that change, each with its text at that time. It is checked as a dry run of the import
(ADR-0087) and saved through the same import when the person approves it.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from . import project_files as pf
from .security import Principal

ANSWER_CHARS = 100_000  # of file text in one answer to an agent; the other files are listed by path
MAX_CHANGED = 100
MAX_CHANGED_CHARS = 1_000_000


def select(files: dict[str, str], wanted: list[Any]) -> dict[str, Any]:
    """The files at these paths or in these folders (all without any), as many as fit in one answer."""
    paths = list(files)
    if wanted:
        if not all(isinstance(w, str) and w.strip("/") for w in wanted):
            raise ValueError("paths must be a list of file or folder paths")
        found: set[str] = set()
        for w in wanted:
            folder = w.strip("/") + "/"
            hits = {x for x in files if x == w or x.startswith(folder)}
            if not hits:
                raise ValueError(f"{w!r} is not in the project; leave paths out to see what is")
            found |= hits
        paths = [x for x in files if x in found]
    out: dict[str, str] = {}
    omitted: list[str] = []
    size = 0
    for path in paths:
        if out and size + len(files[path]) > ANSWER_CHARS:
            omitted.append(path)
            continue
        out[path] = files[path]
        size += len(files[path])
    return {"files": out, "omitted": omitted}


def _breaks(p: Principal, project: str, want: pf.ProjectFiles, changed: set[str]) -> list[dict[str, Any]]:
    """Plan the changed models with the engine (ADR-0073), and say what each one takes away from others (ADR-0068)."""
    from . import drafts, suggest_tests
    from . import transform as tf

    defs = [
        tf.ModelDef(
            name=name,
            namespace=m.get("namespace") or tf.default_namespace(project),
            sql=m["sql"],
            materialization=m.get("materialization") or "table",
            unique_key=tuple(m.get("unique_key") or ()),
        )
        for name, m in want.models.items()
    ]
    planned = tf.plan(defs)
    known = {
        d.name: {"table": f"{d.namespace}.{d.name}", "output_columns": suggest_tests.output_columns(d.sql)}
        for d in defs
    }
    now = {m["model"]: m for m in drafts._tool(p, "list_models", {"project": project})["models"]}
    out = []
    for d in defs:
        if d.name not in changed:
            continue
        try:
            drafts._check_plans(p, planned, d.name, known)
            if d.name not in now:
                continue
            tests = want.models[d.name].get("tests") or []
            lost = drafts.lost_columns(p, now[d.name], d.sql, list(d.unique_key), tests)
        except ValueError as e:
            raise ValueError(f"models/{d.name}: {e}") from None
        # A model that is changed in the same request is in the diff, and has just been planned.
        lost["used_by"] = [
            u
            for u in lost["used_by"]
            if not (u["kind"] == "model" and u.get("project") == project and u["name"] in changed)
        ]
        if lost["removed_columns"]:
            out.append({"model": d.name, **lost})
    return out


def check(p: Principal, project: str, given: dict[str, str], db: Session) -> dict[str, Any]:
    """What to show for approval. Raises ``ValueError`` or an HTTP error with what to fix."""
    from .routers import project_files as routes

    now = routes.project_files(project, p, db)
    files = {k: v for k, v in given.items() if now["files"].get(k) != v}
    if not files:
        raise ValueError("nothing would change")
    if len(files) > MAX_CHANGED or sum(len(v) for v in files.values()) > MAX_CHANGED_CHARS:
        raise ValueError(f"a request can change at most {MAX_CHANGED} files and {MAX_CHANGED_CHARS:,} characters")
    if pf.ROOT in files:
        raise ValueError(f"{pf.ROOT} cannot be changed")
    merged = {**now["files"], **files}
    plan = routes.import_files(
        now["project"], routes.ImportIn(files=merged, dry_run=True, expected_state=now["state"]), p, db
    )
    unused = [x for x in files if x in plan["ignored"]]
    if unused:
        raise ValueError(
            f"{unused[0]} would not be used. A project has models/<name>.sql with models/<name>.json, "
            "dashboards/<folder>/dashboard.json with the .sql file of each widget it names, and notebooks/<name>.py"
        )
    changes = [c for c in plan["changes"] if c["action"] in ("create", "update")]
    if not changes:
        raise ValueError("nothing would change")
    models = {c["name"] for c in changes if c["kind"] == "model"}
    return {
        "project": now["project"],
        "files": files,
        "base": {k: now["files"].get(k) for k in files},
        "changes": changes,
        "breaks": _breaks(p, now["project"], pf.parse(merged), models) if models else [],
    }


def apply(payload: dict[str, Any], p: Principal, db: Session) -> dict[str, Any]:
    """Save the files of an approved request, unless one of them was changed since it was made."""
    from fastapi import HTTPException

    from .routers import project_files as routes

    now = routes.project_files(payload["project"], p, db)
    for path, before in payload["base"].items():
        if now["files"].get(path) != before:
            raise HTTPException(409, f"{path} was changed since this request was made")
    body = routes.ImportIn(files={**now["files"], **payload["files"]}, dry_run=False, expected_state=now["state"])
    done = routes.import_files(payload["project"], body, p, db)
    changed = [c for c in done["changes"] if c["action"] in ("create", "update")]
    models = [c["name"] for c in changed if c["kind"] == "model"]
    return {"project": done["project"], "changed": len(changed), "models": models}
