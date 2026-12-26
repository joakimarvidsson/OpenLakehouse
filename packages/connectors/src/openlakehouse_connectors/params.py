"""Parameter validation shared by the connector pipelines (pure functions; no services needed).

Pipeline parameters are flat scalars (``base.Param`` types), so structured options are passed as
JSON strings and validated here. Every error message is safe to show: it never echoes a secret.
"""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlsplit

from .documents import KINDS as DOCUMENTS
from .documents import kind_of

IDENT = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
COLUMN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
SOURCE_TABLE = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,127}(\.[A-Za-z_][A-Za-z0-9_$]{0,127})?$")
MODES = ("append", "replace", "merge")
METADATA_COLUMNS = ("_source", "_batch_id", "_ingested_at")
BRONZE_PREFIX = "brz_"


class ParamError(ValueError):
    """Invalid connector parameters."""


def target(namespace: str | None, table: str | None) -> str:
    """``brz_<x>.<table>``; connectors only ever write Bronze."""
    ns, tbl = (namespace or "").strip(), (table or "").strip()
    if not ns or not tbl:
        raise ParamError("target_namespace and target_table are required")
    if not ns.startswith(BRONZE_PREFIX) or not IDENT.match(ns) or len(ns) <= len(BRONZE_PREFIX):
        raise ParamError(f"target_namespace must be a Bronze namespace (brz_<name>, lowercase), got {ns!r}")
    if not IDENT.match(tbl):
        raise ParamError(f"target_table must match {IDENT.pattern}, got {tbl!r}")
    return f"{ns}.{tbl}"


def columns(value: str | None, what: str) -> list[str]:
    cols = [c.strip() for c in (value or "").split(",") if c.strip()]
    for c in cols:
        if not COLUMN.match(c):
            raise ParamError(f"{what}: invalid column name {c!r}")
    if len(set(cols)) != len(cols):
        raise ParamError(f"{what}: duplicate column names")
    return cols


def mode(value: str | None, merge_keys: str | None) -> tuple[str, list[str]]:
    m = (value or "append").strip().lower()
    if m not in MODES:
        raise ParamError(f"mode must be one of {list(MODES)}, got {value!r}")
    keys = columns(merge_keys, "merge_keys")
    if m == "merge" and not keys:
        raise ParamError("merge mode requires merge_keys (comma-separated column names)")
    if m != "merge" and keys:
        raise ParamError("merge_keys is only valid with mode=merge")
    if set(keys) & set(METADATA_COLUMNS):
        raise ParamError("merge_keys cannot include ingestion metadata columns")
    return m, keys


def json_object(value: str | None, what: str) -> dict[str, Any]:
    if value is None or not str(value).strip():
        return {}
    try:
        obj = json.loads(value)
    except json.JSONDecodeError as e:
        raise ParamError(f"{what} must be a JSON object: {e.msg} at position {e.pos}") from None
    if not isinstance(obj, dict):
        raise ParamError(f"{what} must be a JSON object")
    return obj


def http_url(value: str, what: str) -> str:
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ParamError(f"{what} must be an http(s) URL")
    if parts.username or parts.password:
        raise ParamError(f"{what} must not contain credentials; register a connection with a secret instead")
    return value


# ------------------------------------------------------------------------------- SQL
def sql_source(table: str | None, query: str | None) -> tuple[str | None, str | None]:
    t, q = (table or "").strip() or None, (query or "").strip() or None
    if bool(t) == bool(q):
        raise ParamError("set exactly one of table or query")
    if t and not SOURCE_TABLE.match(t):
        raise ParamError(f"table must be <table> or <schema>.<table>, got {t!r}")
    if q:
        q = q.rstrip().rstrip(";").strip()
        if ";" in q:
            raise ParamError("query must be a single statement")
        if not re.match(r"^(select|with)\b", q, re.I):
            raise ParamError("query must be a SELECT (or WITH ... SELECT) statement")
    return t, q


# ------------------------------------------------------------------------------- REST paginators
# Allowed options per paginator style, with defaults, mapped onto dlt's paginator classes.
PAGINATORS: dict[str, dict[str, Any]] = {
    "none": {},
    "auto": {},
    "page_number": {
        "page_param": "page",
        "base_page": 1,
        "total_path": None,
        "maximum_page": None,
        "stop_after_empty_page": True,
    },
    "offset": {
        "limit": None,
        "offset_param": "offset",
        "limit_param": "limit",
        "total_path": None,
        "maximum_offset": None,
        "stop_after_empty_page": True,
    },
    "cursor": {"cursor_path": None, "cursor_param": "cursor"},
    "link_header": {"links_next_key": "next"},
    "json_link": {"next_url_path": "next"},
}
_INT_OPTS = {"base_page", "maximum_page", "limit", "maximum_offset"}
_REQUIRED = {"offset": ("limit",), "cursor": ("cursor_path",)}


def paginator_options(style: str | None, options: str | None) -> tuple[str, dict[str, Any]]:
    """Validate a paginator style + JSON options; return (style, complete options)."""
    s = (style or "auto").strip().lower()
    if s not in PAGINATORS:
        raise ParamError(f"paginator must be one of {list(PAGINATORS)}, got {style!r}")
    given = json_object(options, "paginator_options")
    allowed = PAGINATORS[s]
    unknown = set(given) - set(allowed)
    if unknown:
        raise ParamError(f"paginator {s} does not accept options {sorted(unknown)}; allowed: {sorted(allowed)}")
    out = {**allowed, **given}
    for k, v in out.items():
        if v is None:
            continue
        if k in _INT_OPTS and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
            raise ParamError(f"paginator option {k} must be a non-negative integer")
        if k == "stop_after_empty_page" and not isinstance(v, bool):
            raise ParamError("paginator option stop_after_empty_page must be true or false")
        if k not in _INT_OPTS and k != "stop_after_empty_page" and not isinstance(v, str):
            raise ParamError(f"paginator option {k} must be a string")
    for k in _REQUIRED.get(s, ()):
        if out.get(k) in (None, ""):
            raise ParamError(f"paginator {s} requires option {k}")
    if s == "offset" and out["limit"] == 0:
        raise ParamError("paginator option limit must be positive")
    return s, out


def build_paginator(style: str, opts: dict[str, Any]) -> Any:
    """Instantiate the dlt paginator for a validated style/options pair (None = dlt auto-detection)."""
    from dlt.sources.helpers.rest_client import paginators as p

    if style == "auto":
        return None
    if style == "none":
        return p.SinglePagePaginator()
    if style == "page_number":
        return p.PageNumberPaginator(
            base_page=opts["base_page"],
            page_param=opts["page_param"],
            total_path=opts["total_path"],
            maximum_page=opts["maximum_page"],
            stop_after_empty_page=opts["stop_after_empty_page"],
        )
    if style == "offset":
        return p.OffsetPaginator(
            limit=opts["limit"],
            offset_param=opts["offset_param"],
            limit_param=opts["limit_param"],
            total_path=opts["total_path"],
            maximum_offset=opts["maximum_offset"],
            stop_after_empty_page=opts["stop_after_empty_page"],
        )
    if style == "cursor":
        return p.JSONResponseCursorPaginator(cursor_path=opts["cursor_path"], cursor_param=opts["cursor_param"])
    if style == "link_header":
        return p.HeaderLinkPaginator(links_next_key=opts["links_next_key"])
    if style == "json_link":
        return p.JSONLinkPaginator(next_url_path=opts["next_url_path"])
    raise ParamError(f"unsupported paginator {style}")  # pragma: no cover — validated before


# ------------------------------------------------------------------------------- files
FORMATS = ("auto", "csv", "json", "jsonl", "parquet", "document")
_EXT = {".csv": "csv", ".json": "json", ".jsonl": "jsonl", ".ndjson": "jsonl", ".parquet": "parquet"}


def file_format(fmt: str | None, source: str) -> str:
    f = (fmt or "auto").strip().lower()
    if f not in FORMATS:
        raise ParamError(f"format must be one of {list(FORMATS)}, got {fmt!r}")
    if f != "auto":
        return f
    path = urlsplit(source).path.lower()
    for ext, name in _EXT.items():
        if path.endswith(ext):
            return name
    if kind_of(path):
        return "document"
    raise ParamError(
        "cannot infer format from the file name; set format to csv, json, jsonl or parquet, or load a document "
        f"({', '.join(DOCUMENTS)})"
    )


def file_source(source: str | None) -> tuple[str, str]:
    """Classify a file source: ("landing", path) | ("s3", url) | ("http", url)."""
    s = (source or "").strip()
    if not s:
        raise ParamError("source is required (landing/<path>, s3://bucket/key or http(s)://...)")
    scheme = urlsplit(s).scheme.lower()
    if scheme == "s3":
        parts = urlsplit(s)
        if not parts.netloc or not parts.path.strip("/"):
            raise ParamError("s3 source must be s3://<bucket>/<key>")
        return "s3", s
    if scheme in ("http", "https"):
        return "http", http_url(s, "source")
    if scheme:
        raise ParamError(f"unsupported source scheme {scheme!r}")
    if not s.lstrip("/").startswith("landing/"):
        raise ParamError("paths in the platform bucket must be under landing/ (upload with POST /api/files/landing)")
    return "landing", s.lstrip("/")
