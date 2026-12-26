"""Read the data of the Numerai Classic tournament from Numerai, over the internet and only the parts that are needed.

Numerai's API gives an address for each file, without a key. The files are large (many hundred columns for each stock
and date), so they are read in ranges: the dates first, and then only the wanted columns of the parts that hold the
wanted dates. Nothing is sent to Numerai but the names of the files.
"""

from __future__ import annotations

import io
import json
import re
from collections.abc import Iterator
from typing import Any

import httpx
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from openlakehouse.pipelines.download import SourceError, ask, client

WHAT = "Numerai"
QUERY = "query ($filename: String!) { dataset(filename: $filename) }"
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,127}$")
TAIL = 65_536


class RemoteFile(io.RawIOBase):
    """A file at an address, read in ranges."""

    def __init__(self, http: httpx.Client, url: str, wait_s: float = 1.0) -> None:
        self.http, self.url, self.wait_s, self.at, self.loaded = http, url, wait_s, 0, 0
        r = self._range(f"bytes=-{TAIL}")
        self.tail, self.size = r.content, int(r.headers["content-range"].rsplit("/", 1)[-1])

    def _range(self, wanted: str) -> httpx.Response:
        # 206 is an answer with a part. A server that sends the whole file instead would be many gigabytes.
        r = ask(self.http, self.url, WHAT, self.wait_s, (206,), headers={"Range": wanted})
        self.loaded += len(r.content)
        return r

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self.at

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        self.at = {io.SEEK_SET: 0, io.SEEK_CUR: self.at, io.SEEK_END: self.size}[whence] + offset
        return self.at

    def read(self, size: int = -1) -> bytes:
        end = self.size if size is None or size < 0 else min(self.at + size, self.size)
        if self.at >= end:
            return b""
        start, first_known = self.at, self.size - len(self.tail)
        if start >= first_known:
            part = self.tail[start - first_known : end - first_known]
        else:
            part = self._range(f"bytes={start}-{end - 1}").content
        self.at = start + len(part)
        return part

    def readall(self) -> bytes:
        return self.read()


class Tournament:
    def __init__(
        self, url: str, version: str, transport: httpx.BaseTransport | None = None, wait_s: float = 1.0
    ) -> None:
        self.url, self.version, self.wait_s, self.http = url, version, wait_s, client(transport)
        self.loaded = 0

    def __enter__(self) -> Tournament:
        return self

    def __exit__(self, *_: object) -> None:
        self.http.close()

    def _address(self, name: str) -> str:
        question = {"query": QUERY, "variables": {"filename": f"{self.version}/{name}"}}
        r = ask(self.http, self.url, WHAT, self.wait_s, question=question)
        try:
            found = r.json()["data"]["dataset"]
        except (ValueError, KeyError, TypeError):
            found = None
        if not isinstance(found, str) or not found.startswith(("http://", "https://")):
            raise SourceError(f"{WHAT} has no file {self.version}/{name}: {r.text[:200]}")
        return found

    def feature_set(self, name: str) -> list[str]:
        r = ask(self.http, self._address("features.json"), WHAT, self.wait_s)
        try:
            sets = json.loads(r.text)["feature_sets"]
        except (ValueError, KeyError, TypeError) as e:
            raise SourceError(f"{WHAT} describes its features in a format that this pipeline does not know") from e
        if name not in sets:
            raise ValueError(f"{WHAT} {self.version} has no feature set {name!r}. It has {', '.join(sorted(sets))}")
        if bad := [f for f in sets[name] if not NAME_RE.fullmatch(str(f))]:
            raise SourceError(f"{WHAT} has features with names that this pipeline does not accept: {bad[:3]}")
        return list(sets[name])

    def open(self, name: str) -> Part:
        remote = RemoteFile(self.http, self._address(name), self.wait_s)
        return Part(remote, name.removesuffix(".parquet"))


class Part:
    """One file of the tournament: train, validation or live."""

    def __init__(self, remote: RemoteFile, data_type: str) -> None:
        self.remote, self.data_type = remote, data_type
        self.file = pq.ParquetFile(pa.PythonFile(remote, mode="r"), pre_buffer=True)
        self.columns = {f.name: f.type for f in self.file.schema_arrow}
        if missing := {"numerai_ticker", "date"} - set(self.columns):
            raise SourceError(f"{WHAT}'s file {data_type}.parquet has no column {', '.join(sorted(missing))}")
        self.groups = [_days(self._read(i, ["date"])["date"]) for i in range(self.file.num_row_groups)]

    def _read(self, group: int, columns: list[str]) -> pa.Table:
        return self.file.read_row_group(group, columns=columns, use_pandas_metadata=False)

    def dates(self) -> list[str]:
        return sorted({d for g in self.groups for d in pc.unique(g).to_pylist() if d is not None})

    def numeric(self, features: list[str]) -> list[str]:
        if unknown := [f for f in features if f not in self.columns]:
            raise SourceError(f"{WHAT}'s file {self.data_type}.parquet has no column {unknown[0]}")
        return [f for f in features if _is_number(self.columns[f])]

    def rows(self, features: list[str], wanted: set[str]) -> Iterator[pa.Table]:
        """The rows of the wanted dates, with the names that the tables here use."""
        wanted_array = pa.array(sorted(wanted), pa.string())
        target = ["target"] if "target" in self.columns else []
        for i, days in enumerate(self.groups):
            hit = pc.is_in(days, value_set=wanted_array)
            if not pc.any(hit).as_py():
                continue
            t = self._read(i, ["numerai_ticker", *features, *target]).filter(hit)
            n = t.num_rows
            cols: dict[str, Any] = {
                "id": t["numerai_ticker"].cast(pa.string()),
                "era": days.filter(hit),
                "data_type": pa.array([self.data_type] * n, pa.string()),
                **{f: t[f].cast(pa.float64()) for f in features},
                "target": t["target"].cast(pa.float64()) if target else pa.nulls(n, pa.float64()),
            }
            yield pa.table(cols)


def _is_number(t: pa.DataType) -> bool:
    return pa.types.is_integer(t) or pa.types.is_floating(t)


def _days(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """Dates as text, 2026-01-31, whether they come as text, dates or times."""
    if pa.types.is_dictionary(column.type):
        column = column.cast(column.type.value_type)
    if not (pa.types.is_string(column.type) or pa.types.is_large_string(column.type)):
        column = pc.strftime(column.cast(pa.timestamp("us")), format="%Y-%m-%d")
    return pc.utf8_slice_codeunits(column.cast(pa.string()), 0, 10)
