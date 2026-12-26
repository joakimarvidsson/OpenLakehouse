"""A project as text files (ADR-0087), so that its SQL models, dashboards and notebooks can live in Git.

``to_files`` and ``parse`` are each other's opposite. The layout::

    openlakehouse.json                 format and project name
    models/<name>.sql                  the SQL of a model
    models/<name>.json                 its schema, description, tests and how it is built (optional)
    dashboards/<name>/dashboard.json   settings and widgets
    dashboards/<name>/<n>-<title>.sql  the query of a widget (one that shows a metric has its name in dashboard.json)
    notebooks/<name>.py                a notebook

The order of keys and widgets is fixed and nothing that changes by itself, such as ids, times and users, is written, so
that a diff shows only what people changed.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .notebooks import NAME_RE

FORMAT = 1
ROOT = "openlakehouse.json"
MODEL_KEYS = ("namespace", "description", "materialization", "unique_key", "tests")
DASHBOARD_KEYS = ("name", "description", "layout", "parameters", "cache_ttl_s", "refresh_cron", "refresh_timezone")
WIDGET_KEYS = ("title", "engine", "chart", "position")
MAX_FILES = 2000
MAX_BYTES = 10_000_000
MAX_NOTEBOOK_BYTES = 1024 * 1024  # as the notebook server

_MODEL = re.compile(r"^models/([^/]+)\.(sql|json)$")
_DASHBOARD = re.compile(r"^dashboards/([^/]+)/([^/]+)$")
_NOTEBOOK = re.compile(r"^notebooks/([^/]+)\.py$")


class FilesError(ValueError):
    """The files are not a project; the message names the file."""


@dataclass
class ProjectFiles:
    models: dict[str, dict[str, Any]] = field(default_factory=dict)  # name -> sql and the MODEL_KEYS that were given
    dashboards: list[dict[str, Any]] = field(default_factory=list)  # DASHBOARD_KEYS and widgets with their sql
    notebooks: dict[str, str] = field(default_factory=dict)  # name -> source
    ignored: list[str] = field(default_factory=list)


def text(sql: str) -> str:
    """SQL as it is compared and stored: line endings and blank ends differ between editors."""
    return sql.replace("\r\n", "\n").strip()


def source(code: str) -> str:
    """A notebook as it is compared and stored: Git may give a checkout other line endings."""
    return code.replace("\r\n", "\n")


def _json(value: Any) -> str:
    return json.dumps(value, indent=2, ensure_ascii=False) + "\n"


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "untitled"


def _unique(name: str, used: set[str]) -> str:
    out, n = name, 2
    while out in used:
        out, n = f"{name}-{n}", n + 1
    used.add(out)
    return out


def to_files(
    project: str, models: list[dict[str, Any]], dashboards: list[dict[str, Any]], notebooks: dict[str, str]
) -> dict[str, str]:
    """The files of a project. A model in the project's own schema has no ``namespace``, so that the files can be
    imported into another project without writing to the tables of this one. ``dashboards`` have the content of
    ``versions.dashboard_content`` with the SQL of saved queries filled in."""
    out = {ROOT: _json({"format": FORMAT, "project": project})}
    for m in sorted(models, key=lambda m: m["name"]):
        out[f"models/{m['name']}.sql"] = text(m["sql"]) + "\n"
        out[f"models/{m['name']}.json"] = _json({k: m[k] for k in MODEL_KEYS if k != "namespace" or m[k]})
    used: set[str] = set()
    for d in sorted(dashboards, key=lambda d: d["name"]):
        folder = f"dashboards/{_unique(slug(d['name']), used)}"
        widgets = []
        for i, w in enumerate(d["widgets"], 1):
            if w.get("metric"):
                widgets.append({k: w[k] for k in (*WIDGET_KEYS, "metric")})
                continue
            file = f"{i:02d}-{slug(w['title'])}.sql"
            out[f"{folder}/{file}"] = text(w["sql"]) + "\n"
            widgets.append({**{k: w[k] for k in WIDGET_KEYS}, "sql": file})
        out[f"{folder}/dashboard.json"] = _json({**{k: d[k] for k in DASHBOARD_KEYS}, "widgets": widgets})
    for name in sorted(notebooks):
        out[f"notebooks/{name}.py"] = source(notebooks[name])
    return out


def _load(files: dict[str, str], path: str, known: tuple[str, ...]) -> dict[str, Any]:
    try:
        value = json.loads(files[path])
    except json.JSONDecodeError as e:
        raise FilesError(f"{path}: not valid JSON ({e.msg}, line {e.lineno})") from None
    if not isinstance(value, dict):
        raise FilesError(f"{path}: must be a JSON object")
    unknown = sorted(set(value) - set(known))
    if unknown:  # a typing mistake would otherwise be dropped without a word
        raise FilesError(f"{path}: unknown keys {', '.join(unknown)}")
    return value


def parse(files: dict[str, str]) -> ProjectFiles:
    if len(files) > MAX_FILES or sum(len(v) for v in files.values()) > MAX_BYTES:
        raise FilesError(f"A project has at most {MAX_FILES} files and {MAX_BYTES // 1_000_000} MB")
    if ROOT not in files:
        raise FilesError(f"{ROOT} is missing: choose the folder that contains it")
    root = _load(files, ROOT, ("format", "project"))
    if root.get("format") != FORMAT:
        raise FilesError(f"{ROOT}: format {root.get('format')!r} is not supported (this version reads {FORMAT})")
    out, folders = ProjectFiles(), set()
    for path in sorted(files):
        m, d, n = _MODEL.match(path), _DASHBOARD.match(path), _NOTEBOOK.match(path)
        if m:
            name, kind = m.groups()
            if kind == "json":
                if f"models/{name}.sql" not in files:
                    raise FilesError(f"models/{name}.sql is missing")
                out.models.setdefault(name, {}).update({"namespace": None, **_load(files, path, MODEL_KEYS)})
            else:
                sql = text(files[path])
                if not sql:
                    raise FilesError(f"{path} is empty")
                out.models.setdefault(name, {})["sql"] = sql
        elif d and (d[2] == "dashboard.json" or d[2].endswith(".sql")):
            folders.add(d[1])
        elif n:
            if not NAME_RE.fullmatch(n[1]):
                raise FilesError(
                    f"{path}: a notebook name has 1-64 of A-Z a-z 0-9 _ - and starts with a letter or digit"
                )
            out.notebooks[n[1]] = source(files[path])
            if len(out.notebooks[n[1]].encode()) > MAX_NOTEBOOK_BYTES:
                raise FilesError(f"{path} is larger than 1 MiB")
        elif path != ROOT:
            out.ignored.append(path)
    names: dict[str, str] = {}
    for f in sorted(folders):
        path = f"dashboards/{f}/dashboard.json"
        if path not in files:
            raise FilesError(f"{path} is missing")
        board = _load(files, path, (*DASHBOARD_KEYS, "widgets"))
        widgets, used = board.get("widgets", []), set()
        if not isinstance(widgets, list) or not all(isinstance(w, dict) for w in widgets):
            raise FilesError(f"{path}: widgets must be a list of objects")
        board["widgets"] = []
        for w in widgets:
            unknown = sorted(set(w) - {*WIDGET_KEYS, "sql", "metric"})
            if unknown:
                raise FilesError(f"{path}: unknown widget keys {', '.join(unknown)}")
            if w.get("metric") is not None and "sql" not in w:
                board["widgets"].append(w)
                continue
            query = f"dashboards/{f}/{w.get('sql')}"
            if not isinstance(w.get("sql"), str) or not text(files.get(query, "")):
                raise FilesError(
                    f"{path}: the query file {w.get('sql')!r} of widget {w.get('title')!r} is missing or empty"
                )
            used.add(query)
            board["widgets"].append({**w, "sql": text(files[query])})
        out.ignored += [x for x in files if x.startswith(f"dashboards/{f}/") and x not in used and x.endswith(".sql")]
        name = board.get("name")
        if not isinstance(name, str) or not name:
            raise FilesError(f"{path}: name is missing")
        if name in names:
            raise FilesError(f"{path} and {names[name]} have the same name {name!r}")
        names[name] = path
        out.dashboards.append(board)
    out.ignored.sort()
    return out
