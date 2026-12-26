"""Loading files from the landing zone with the assistant (ADR-0102): which files there are, and the check of a run of
``ingest_file`` that the assistant proposes. It works with names, sizes and times only, and never opens a file."""

from __future__ import annotations

import re
from fnmatch import fnmatchcase
from os.path import commonprefix
from typing import Any

from .landing import DOCUMENT_EXT, PREFIX
from .security import Principal

MAX_LISTED = 1000
NAMED = 5  # files named in the reason of a proposal
FORMATS = {".csv": "csv", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl", ".parquet": "parquet"}
FORMATS |= dict.fromkeys(DOCUMENT_EXT, "document")
MODES = ("append", "replace")


def listed(files: list[dict[str, Any]], containing: str = "", limit: int = 50) -> dict[str, Any]:
    """The newest files of a listing of the landing zone, with the format each would be loaded as."""
    found = [f for f in files if containing.lower() in f["path"].lower() and _format(f["path"])]
    found.sort(key=lambda f: (str(f["modified"]), f["path"]), reverse=True)
    shown = [{**f, "format": _format(f["path"])} for f in found[: max(1, min(limit, MAX_LISTED))]]
    return {"files": shown, "total": len(found)}


def _format(path: str) -> str | None:
    name = path.lower().rsplit("/", 1)[-1]
    return FORMATS.get("." + name.rsplit(".", 1)[-1]) if "." in name else None


def _snake(text: str) -> str:
    name = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")[:60]
    return name if name[:1].isalpha() else f"t_{name}".rstrip("_")


def _match(path: str, paths: list[str]) -> tuple[str, list[str]]:
    """The source for ``ingest_file`` and the files it covers. A model can name a file, a folder or a pattern, with or
    without ``landing/``, or only the name of a file that is there once."""
    want = path.strip().strip("/")
    if not want:
        raise ValueError("path is missing: give a file, or a folder for all its files; list_files shows them")
    want = want if want.startswith(f"{PREFIX}/") or want == PREFIX else f"{PREFIX}/{want}"
    if want in paths:
        return want, [want]
    folder = want.removesuffix("/*")
    inside = [p for p in paths if p.rsplit("/", 1)[0] == folder]
    if inside:
        endings = {p.rsplit("/", 1)[-1].rpartition(".")[2] for p in inside}
        return f"{folder}/*" + (f".{endings.pop()}" if len(endings) == 1 else ""), inside
    where, _, name = want.rpartition("/")
    if "*" in name:
        found = [p for p in paths if p.rsplit("/", 1)[0] == where and fnmatchcase(p.rsplit("/", 1)[-1], name)]
        if found:
            return want, found
    same = [p for p in paths if p.rsplit("/", 1)[-1].lower() == name.lower()]
    if len(same) == 1:
        return same[0], same
    raise ValueError(f"no file matches {path!r}; the files are {(same or paths)[:20]}" if paths else "no files yet")


def _name(source: str, found: list[str]) -> str:
    """A table name for one file, or for several: what their names begin with, or else their folder."""
    stems = [f.rsplit("/", 1)[-1].rsplit(".", 1)[0] for f in found]
    same = re.sub(r"[\W\d_]+$", "", commonprefix(stems)) if len(stems) > 1 else stems[0]
    return _snake(same if len(same) > 2 or len(stems) == 1 else ([*source.split("/")[1:-1]] or ["files"])[-1])


def _target(table: str, source: str, found: list[str], fmt: str) -> tuple[str, str]:
    """Bronze namespace and table. Files are only loaded into Bronze, so another layer is an error, and a name without
    a namespace goes to one for files or documents."""
    ns, _, name = table.strip().removeprefix("lakehouse.").rpartition(".")
    if not name:
        name = "passages" if fmt == "document" else _name(source, found)
    if not ns:
        ns = "brz_docs" if fmt == "document" else "brz_files"
    if not ns.startswith("brz_"):
        raise ValueError(f"files are loaded into a Bronze table first: use a namespace that starts with brz_, not {ns}")
    return ns, name


def check(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A run of the pipeline ``ingest_file``, as a proposal to start it."""
    from . import actions, drafts, llm

    paths = sorted(f["path"] for f in drafts._tool(p, "list_files", {"limit": MAX_LISTED})["files"])
    source, found = _match(str(args.get("path") or ""), paths)
    formats = sorted({_format(f) or "" for f in found})
    if len(formats) > 1:
        endings = sorted({f"{source.rpartition('/')[0]}/*.{f.rpartition('.')[2]}" for f in found})
        raise ValueError(f"these files have different formats; load them one format at a time: {', '.join(endings)}")
    fmt = formats[0]
    ns, table = _target(str(args.get("table") or ""), source, found, fmt)
    mode = str(args.get("mode") or "append")
    if mode not in MODES:
        raise ValueError(f"mode must be one of {list(MODES)}")
    params: dict[str, Any] = {"source": source, "target_namespace": ns, "target_table": table, "mode": mode}
    if "*" in source:
        params["format"] = fmt  # the ending is not in the pattern
    searchable = fmt == "document" and llm.embedding_configured()
    if searchable:
        params["searchable"] = True
    actions.check_params("ingest_file", params)
    try:
        drafts._tool(p, "describe_table", {"namespace": ns, "table": table})
        into = f"the table {ns}.{table}, " + ("in place of its rows" if mode == "replace" else "added to its rows")
    except ValueError:
        into = f"a new table {ns}.{table}"
    names = ", ".join(f.rsplit("/", 1)[-1] for f in found[:NAMED])
    more = f" and {len(found) - NAMED} more" if len(found) > NAMED else ""
    reason = f"Load {len(found)} file{'s' if len(found) > 1 else ''} ({names}{more}) into {into}."
    if searchable:
        reason += " The passages can then be searched by meaning."
    return {"pipeline": "ingest_file", "params": params, "reason": reason}
