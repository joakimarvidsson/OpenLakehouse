"""What many tables look like, without opening each of them every time (ADR-0206).

The start page, the search and the SQL editor want the columns, the comment and the size of every table. With hundreds
of tables that takes seconds, because the catalog sends the whole metadata of each. The catalog also gives a mark (an
ETag) with it, and answers "not modified" to who shows the mark again. So each table is still asked for with the
caller's own rights, every time, but only one that changed is sent and read again."""

from __future__ import annotations

import threading
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from pyiceberg.catalog import Catalog
from pyiceberg.catalog.rest import Endpoints, RestCatalog, TableResponse
from pyiceberg.table.metadata import TableMetadata

from .catalog import _ts
from .restricted import visible_tables

_MOST = 20_000  # outlines that are kept; a table takes a few kilobytes


@dataclass(frozen=True)
class Outline:
    namespace: str
    name: str
    comment: str
    columns: tuple[tuple[str, str, str], ...]  # name, type, description
    last_updated: str | None
    current_snapshot_id: str | None
    total_records: int


# Keyed by the address of the table in its catalog, for all callers: what is here is only given to somebody for whom
# the catalog has just answered for this table.
_seen: dict[str, tuple[str, Outline]] = {}
_lock = threading.Lock()


def _read(name: tuple[str, ...], md: TableMetadata) -> Outline:
    snap = md.current_snapshot()
    summary = snap.summary.additional_properties if snap and snap.summary else {}
    return Outline(
        namespace=".".join(name[:-1]),
        name=name[-1],
        comment=md.properties.get("comment", ""),
        columns=tuple((f.name, str(f.field_type), f.doc or "") for f in md.schema().fields),
        last_updated=_ts(md.last_updated_ms),
        current_snapshot_id=str(snap.snapshot_id) if snap else None,
        total_records=int(summary.get("total-records", 0)),
    )


def outline(cat: Catalog, name: tuple[str, ...]) -> Outline:
    """What one table looks like now. Raises what ``load_table`` raises, as when the caller may not see it."""
    if not isinstance(cat, RestCatalog):
        return _read(name, cat.load_table(name).metadata)
    url = cat.url(Endpoints.load_table, **cat._split_identifier_for_path(name))
    with _lock:
        seen = _seen.get(url)
    headers = {"X-Iceberg-Access-Delegation": None}  # no keys to the files: nothing here reads them
    if seen:
        headers["If-None-Match"] = seen[0]
    got = cat._session.get(url, headers=headers)
    if seen and got.status_code == 304:
        return seen[1]
    if got.status_code != 200:  # the client knows what to do, such as signing in again or raising the right error
        return _read(name, cat.load_table(name).metadata)
    found = _read(name, TableResponse.model_validate_json(got.text).metadata)
    if mark := got.headers.get("etag"):
        with _lock:
            if len(_seen) >= _MOST:
                _seen.clear()
            _seen[url] = (mark, found)
    return found


def outlines(cat: Catalog, names: Iterable[tuple[str, ...]] | None = None) -> list[Outline]:
    """What the tables look like, all that the caller sees without ``names``. One that cannot be read is left out."""

    def one(name: tuple[str, ...]) -> Outline | None:
        try:
            return outline(cat, name)
        except Exception:  # noqa: BLE001 - one unreadable table must not take the others along
            return None

    with ThreadPoolExecutor(8, thread_name_prefix="outline") as pool:
        if names is None:
            names = [t for found in pool.map(lambda ns: visible_tables(cat, ns), cat.list_namespaces()) for t in found]
        return [o for o in pool.map(one, names) if o]
