"""File extraction (CSV, JSON, JSONL, Parquet) from the landing zone, an S3 connection or an HTTP URL.

Files are read with PyArrow's readers (no dlt filesystem/fsspec stack needed: PyArrow already ships
the S3 client and the format readers the platform uses everywhere else). HTTP downloads are
size-capped and streamed to a temporary file first.
"""

from __future__ import annotations

import fnmatch
import json
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.json as pajson
import pyarrow.parquet as pq
from openlakehouse.connections import ResolvedConnection
from pyarrow import fs

from . import documents
from .arrow import records_to_arrow
from .params import ParamError

MAX_FILES = 1000


def read_stream(f: Any, fmt: str, csv_delimiter: str = ",") -> pa.Table:
    if fmt == "parquet":
        return pq.read_table(f)
    if fmt == "csv":
        return pacsv.read_csv(f, parse_options=pacsv.ParseOptions(delimiter=csv_delimiter))
    if fmt == "jsonl":
        return pajson.read_json(f)
    data = json.load(f)
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        if len(lists) != 1:
            raise ParamError("JSON document must be an array of records or an object with exactly one array")
        data = lists[0]
    if not isinstance(data, list):
        raise ParamError("JSON document must be an array of records")
    return records_to_arrow(data)


def _expand(filesystem: fs.FileSystem, path: str) -> list[str]:
    """Expand a trailing-segment glob (``folder/*.csv``) into sorted file paths."""
    if "*" not in path and "?" not in path:
        info = filesystem.get_file_info(path)
        if info.type != fs.FileType.File:
            raise ParamError(f"file not found: {path.split('/', 1)[-1]}")
        return [path]
    folder, _, pattern = path.rpartition("/")
    if any(c in folder for c in "*?"):
        raise ParamError("wildcards are only allowed in the file name")
    infos = filesystem.get_file_info(fs.FileSelector(folder, recursive=False, allow_not_found=True))
    files = sorted(i.path for i in infos if i.type == fs.FileType.File and fnmatch.fnmatch(i.base_name, pattern))
    if not files:
        raise ParamError(f"no files match {pattern!r}")
    if len(files) > MAX_FILES:
        raise ParamError(f"{len(files)} files match; at most {MAX_FILES} per run")
    return files


def read_from_fs(
    filesystem: fs.FileSystem, path: str, fmt: str, csv_delimiter: str
) -> tuple[list[pa.Table], list[str]]:
    paths = _expand(filesystem, path)
    tables = []
    for p in paths:
        if fmt == "parquet":
            with filesystem.open_input_file(p) as f:
                tables.append(read_stream(f, fmt, csv_delimiter))
        else:
            with filesystem.open_input_stream(p) as f:
                tables.append(read_stream(f, fmt, csv_delimiter))
    return tables, paths


@dataclass
class Documents:
    """What a run read: the passages, and the names of the documents by what happened to them."""

    known: dict[str, str]  # versions that were loaded before, by name
    log: Callable[[str], None]
    tables: list[pa.Table] = field(default_factory=list)
    read: list[str] = field(default_factory=list)
    same: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)

    def add(self, name: str, path: Path, kind: str) -> None:
        if self.known.get(name) == documents.version(path):
            self.same.append(name)  # a scan takes minutes a page, so do not read it for nothing
            return
        self.tables.append(documents.table(name, path, kind, self.log))
        self.read.append(name)


def read_documents(filesystem: fs.FileSystem, path: str, max_bytes: int, out: Documents) -> None:
    with tempfile.TemporaryDirectory(prefix="olh-ingest-") as d:
        for p in _expand(filesystem, path):
            name, target = p.split("/", 1)[-1], Path(d) / "document"
            try:
                kind = documents.kind_of(name)
                if kind is None:
                    raise documents.DocumentError(f"it is not one of {', '.join(documents.KINDS)}")
                if filesystem.get_file_info(p).size > max_bytes:
                    raise documents.DocumentError(f"it is larger than {max_bytes} bytes")
                with filesystem.open_input_stream(p) as f, target.open("wb") as copy:
                    shutil.copyfileobj(f, copy, 1 << 20)
                out.add(name, target, kind)
            except documents.DocumentError as e:
                out.failed.append((name, str(e)))


def read_http_document(url: str, conn: ResolvedConnection | None, max_bytes: int, out: Documents) -> None:
    name = source_uri_http(url)
    with tempfile.TemporaryDirectory(prefix="olh-ingest-") as d:
        path = download(url, conn, max_bytes, Path(d))
        with path.open("rb") as f:  # the address of a page often has no file ending
            kind = documents.kind_of(name) or ("pdf" if f.read(5) == b"%PDF-" else "html")
        try:
            out.add(name, path, kind)
        except documents.DocumentError as e:
            out.failed.append((name, str(e)))


def s3_path(url: str) -> str:
    p = urlsplit(url)
    return f"{p.netloc}/{p.path.lstrip('/')}"


def check_s3_bucket(conn: ResolvedConnection, url: str) -> None:
    if urlsplit(url).netloc != conn.config["bucket"]:
        raise ParamError(f"source bucket must be the connection's bucket {conn.config['bucket']!r}")


def download(url: str, conn: ResolvedConnection | None, max_bytes: int, dest: Path, timeout: float = 60.0) -> Path:
    import httpx

    headers: dict[str, str] = {}
    params: dict[str, str] = {}
    basic = None
    if conn is not None:
        headers = dict(conn.config.get("headers", {}))
        h, params, basic = conn.http_auth()
        headers.update(h)
    target = dest / "download"
    size = 0
    with httpx.stream("GET", url, headers=headers, params=params, auth=basic, timeout=timeout) as r:
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code} downloading {source_uri_http(url)}")
        with target.open("wb") as out:
            for chunk in r.iter_bytes(1 << 20):
                size += len(chunk)
                if size > max_bytes:
                    raise ParamError(f"download exceeds the {max_bytes}-byte limit")
                out.write(chunk)
    return target


def source_uri_http(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.hostname}{f':{p.port}' if p.port else ''}{p.path}"


def read_http(
    url: str, conn: ResolvedConnection | None, fmt: str, csv_delimiter: str, max_bytes: int
) -> list[pa.Table]:
    with tempfile.TemporaryDirectory(prefix="olh-ingest-") as d:
        path = download(url, conn, max_bytes, Path(d))
        if fmt == "parquet":
            return [pq.read_table(path)]
        with path.open("rb") as f:
            return [read_stream(f, fmt, csv_delimiter)]
