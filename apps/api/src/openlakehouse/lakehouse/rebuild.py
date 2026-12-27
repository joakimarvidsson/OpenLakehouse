"""Rebuild the catalog from the files of its tables (ADR-0182).

An Iceberg table describes itself: every commit writes a metadata file next to the data, with the columns, the
partitions and all snapshots. The catalog only knows which of these files is the current one. So when the database of
the catalog is lost, and no backup is recent enough, the tables can be registered again from the object storage.

Only tables that the catalog does not have are looked at. Nothing in the storage is written, moved or deleted, and a
table that the catalog knows is never touched.
"""

from __future__ import annotations

import gzip
import json
import logging
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from pyiceberg.catalog import Catalog
from pyiceberg.exceptions import TableAlreadyExistsError

from ..maintenance import ObjectStore, norm

log = logging.getLogger(__name__)

SUFFIX = ".metadata.json"
READERS = 16


@dataclass(frozen=True)
class Metadata:
    """What one metadata file says about its table."""

    uri: str
    uuid: str
    updated_ms: int
    location: str
    columns: int
    snapshots: int
    manifest_list: str | None  # of the current snapshot; None for a table that was never written
    earlier: tuple[str, ...]  # the metadata files that this one replaced


@dataclass
class Found:
    """A table in the storage that the catalog does not have."""

    name: str
    metadata: Metadata | None = None
    problem: str | None = None  # why it can not be registered
    notes: list[str] = field(default_factory=list)


@dataclass
class Report:
    environment: str
    known: int = 0  # tables that the catalog has and the storage too
    found: list[Found] = field(default_factory=list)
    registered: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)  # by the catalog; try again after its problem is solved

    @property
    def usable(self) -> list[Found]:
        return [f for f in self.found if f.problem is None]


def parse(uri: str, content: bytes) -> Metadata | None:
    """``None`` when the file is not the metadata of a table, for example that of a view."""
    if content[:2] == b"\x1f\x8b":
        content = gzip.decompress(content)
    d = json.loads(content)
    if not isinstance(d, dict) or "table-uuid" not in d or "location" not in d:
        return None
    current = d.get("current-snapshot-id")
    manifests = {s["snapshot-id"]: s.get("manifest-list") for s in d.get("snapshots") or []}
    schemas = {s.get("schema-id"): s for s in d.get("schemas") or []}
    schema = schemas.get(d.get("current-schema-id")) or d.get("schema") or {}
    return Metadata(
        uri=uri,
        uuid=str(d["table-uuid"]),
        updated_ms=int(d.get("last-updated-ms") or 0),
        location=norm(d["location"]).rstrip("/"),
        columns=len(schema.get("fields") or []),
        snapshots=len(manifests),
        manifest_list=norm(manifests[current]) if manifests.get(current) else None,
        earlier=tuple(norm(e["metadata-file"]) for e in d.get("metadata-log") or []),
    )


def newest(versions: list[Metadata]) -> tuple[Metadata, list[str]]:
    """The current metadata file of a table, and what a person should know about the choice.

    The number in the name does not decide: it starts again when a table is deleted and made again under its name. The
    time of the file does not either: it is that of the copy after a restore. The time of the last change is inside."""
    best = max(versions, key=lambda m: (m.updated_ms, len(m.earlier), m.uri))
    notes = []
    if len({m.uuid for m in versions}) > 1:
        notes.append("an older table of this name was deleted; the newer one is used")
    replaced = {e for m in versions for e in m.earlier}
    # A writer that lost against another one leaves a file that no later one names. Older ones do no harm.
    rivals = [m for m in versions if m.uuid == best.uuid and m.uri != best.uri and m.uri not in replaced]
    if any(m.uri not in best.earlier and len(m.earlier) >= len(best.earlier) for m in rivals):
        notes.append("two last versions exist; compare the number of rows with what you expect")
    return best, notes


def table_files(uris: Iterable[str], root: str) -> dict[str, list[str]]:
    """The metadata files of each table, by its name. A table lives in ``<root>/<schema>/<table>/metadata``."""
    out: dict[str, list[str]] = defaultdict(list)
    prefix = norm(root).rstrip("/") + "/"
    for uri in map(norm, uris):
        if not uri.startswith(prefix) or not uri.endswith(SUFFIX):
            continue
        *path, folder, _ = uri[len(prefix) :].split("/")
        if folder == "metadata" and len(path) >= 2 and all(path):
            out[".".join(path)].append(uri)
    return dict(out)


def known_tables(catalog: Catalog) -> set[str]:
    return {".".join(t) for ns in catalog.list_namespaces() for t in catalog.list_tables(ns)}


def scan(
    environment: str,
    root: str,
    store: ObjectStore,
    read: Callable[[str], bytes],
    known: set[str],
    only: Iterable[str] = (),
    skip: Iterable[str] = (),
) -> Report:
    """Look for tables that the catalog does not have. ``only`` and ``skip`` name schemas or tables."""
    objects = {norm(o.uri) for o in store.list(root)}
    only, skip = set(only), set(skip)

    def wanted(name: str) -> bool:
        names = {name, name.rsplit(".", 1)[0]}
        return (not only or bool(names & only)) and not names & skip

    tables = table_files(objects, root)
    report = Report(environment, known=len(known & set(tables)))
    missing = {n: uris for n, uris in sorted(tables.items()) if n not in known and wanted(n)}

    def load(uri: str) -> Metadata | None:
        try:
            return parse(uri, read(uri))
        except (OSError, ValueError, KeyError, TypeError) as e:  # cut off, or not what it claims to be
            log.warning("cannot read %s: %s", uri, e)
            return None

    with ThreadPoolExecutor(READERS) as pool:
        for name, uris in missing.items():
            versions = [m for m in pool.map(load, uris) if m]
            if not versions:
                report.found.append(Found(name, problem="no readable metadata of a table"))
                continue
            best, notes = newest(versions)
            f = Found(name, best, notes=notes)
            if len(versions) < len(uris):
                f.notes.append(f"{len(uris) - len(versions)} metadata files could not be read")
            if best.location != f"{norm(root).rstrip('/')}/{name.replace('.', '/')}":
                f.problem = f"its metadata names another place: {best.location}"
            elif best.manifest_list and best.manifest_list not in objects:
                f.problem = "its data was deleted"
            report.found.append(f)
    return report


def register(report: Report, catalog: Catalog) -> Report:
    """Register the tables that ``scan`` found. A table that somebody made in the meantime is left alone."""
    for f in report.usable:
        assert f.metadata is not None  # noqa: S101 - usable has it
        namespace = f.name.rsplit(".", 1)[0]
        try:
            catalog.create_namespace_if_not_exists(namespace)
            catalog.register_table(f.name, f.metadata.uri)
        except TableAlreadyExistsError:
            f.notes.append("made by somebody else in the meantime")
        except Exception as e:  # noqa: BLE001 - one table that fails must not stop the others
            log.exception("could not register %s", f.name)
            f.problem = f"the catalog refused it: {e}"[:300]
            report.refused.append(f.name)
        else:
            report.registered.append(f.name)
    return report


def forget_lost_principals(admin: Any) -> int:
    """Delete the stored sign-ins of people whose principal the catalog does not have any more. They get a new one with
    their next query."""
    from sqlalchemy import select

    from ..db import CatalogPrincipal, session_scope

    there = admin.principal_client_ids()
    with session_scope() as db:
        lost = [r for r in db.scalars(select(CatalogPrincipal)) if there.get(r.principal) != r.client_id]
        for r in lost:
            db.delete(r)
        db.commit()
    return len(lost)


def run(
    environments: Iterable[str] = (), only: Iterable[str] = (), skip: Iterable[str] = (), apply: bool = False
) -> list[Report]:
    """Look at the environments, all when none is named, and register what is missing with ``apply``."""
    from ..config import get_settings
    from ..maintenance import S3Store
    from ..security import audit
    from . import restricted
    from .catalog import get_catalog
    from .polaris import PolarisAdmin, bootstrap_lakehouse

    s, only, skip = get_settings(), list(only), list(skip)
    wanted = list(environments) or s.environments
    for env in wanted:
        s.catalog_for(env)  # refuses a name that does not exist, before anything is changed
    if apply:
        bootstrap_lakehouse(s)  # an empty catalog has neither roles nor principals yet
    admin, store, reports = PolarisAdmin(s), S3Store(), []

    def read(uri: str) -> bytes:
        with store.fs.open_input_file(uri.removeprefix("s3://")) as f:
            return f.read()

    for env in wanted:
        there = admin.get_catalog(s.catalog_for(env)) is not None
        catalog = get_catalog("write", env) if there else None
        known = known_tables(catalog) if catalog else set()
        report = scan(env, s.warehouse_location_for(env), store, read, known, only, skip)
        if apply and catalog:
            register(report, catalog)
        reports.append(report)
    if apply:
        restricted.sync(admin, force=True)  # readers see the schemas that came back, except the restricted ones
        lost = forget_lost_principals(admin)
        for r in reports:
            audit(
                "catalog.rebuild",
                "allowed",
                None,
                s.catalog_for(r.environment),
                f"{len(r.registered)} tables registered, {lost} sign-ins renewed",
            )
    return reports


def format_reports(reports: list[Report], applied: bool) -> str:
    lines = []
    for r in reports:
        lines.append(f"{r.environment}: {r.known} tables are fine, {len(r.found)} are not in the catalog")
        for f in r.found:
            m = f.metadata
            size = f"{m.columns} columns, {m.snapshots} snapshots" if m else ""
            state = "REGISTERED" if f.name in r.registered else "SKIPPED" if f.problem else "MISSING"
            text = "; ".join(x for x in (f.problem, size, *f.notes) if x)
            lines.append(f"  {state:<10} {f.name}  ({text})")
    if any(r.usable for r in reports) and not applied:
        lines.append("Nothing was changed. A table that was deleted on purpose may be in the list: leave it out with")
        lines.append("--skip <schema or schema.table>. Then run the same command with --apply.")
    if applied:
        lines.append("Restart the api service (and trino and spark in the full profile) so that they sign in again.")
    return "\n".join(lines)
