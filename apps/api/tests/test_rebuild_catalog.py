"""Rebuild the catalog from the files of its tables (ADR-0182), on real Iceberg tables in a local folder.
That it works with Polaris and the object storage is tested in ``scripts/acceptance.sh``, which deletes the database
of the catalog."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pyarrow as pa
import pytest
from openlakehouse.lakehouse import rebuild
from openlakehouse.lakehouse.tables import ensure_namespace
from pyiceberg.catalog.sql import SqlCatalog
from test_maintenance import LocalStore

SCHEMA = pa.schema([("id", pa.int64()), ("px", pa.float64())])


def _rows(n: int) -> pa.Table:
    return pa.table({"id": list(range(n)), "px": [i * 0.5 for i in range(n)]}, SCHEMA)


def _read(uri: str) -> bytes:
    return Path(uri.removeprefix("file://")).read_bytes()


class Lake:
    def __init__(self, tmp: Path):
        self.tmp, self.root = tmp, f"file://{tmp}/wh"
        self.old = self.catalog("old")

    def catalog(self, name: str) -> SqlCatalog:
        return SqlCatalog(name, uri=f"sqlite:///{self.tmp}/{name}.db", warehouse=self.root)

    def table(self, name: str, rows: int = 3, times: int = 2):
        self.old.create_namespace_if_not_exists(name.split(".")[0])
        t = self.old.create_table(name, schema=SCHEMA, location=f"{self.root}/{name.replace('.', '/')}")
        for _ in range(times):
            t.append(_rows(rows))
        return self.old.load_table(name)

    def scan(self, known=(), **kw) -> rebuild.Report:
        return rebuild.scan("prod", self.root, LocalStore(), _read, set(known), **kw)


@pytest.fixture
def lake(tmp_path) -> Lake:
    return Lake(tmp_path)


def _by_name(report: rebuild.Report) -> dict[str, rebuild.Found]:
    return {f.name: f for f in report.found}


def test_all_tables_come_back_with_rows_and_history(lake):
    prices, empty = lake.table("gld_x.prices", times=3), lake.table("brz_x.empty", times=0)
    new = lake.catalog("new")
    report = rebuild.register(lake.scan(), new)
    assert report.registered == ["brz_x.empty", "gld_x.prices"]
    back = new.load_table("gld_x.prices")
    assert back.metadata == prices.metadata  # columns, snapshots and the current one
    assert back.scan().to_arrow().num_rows == 9
    first = back.metadata.snapshots[0].snapshot_id
    assert back.scan(snapshot_id=first).to_arrow().num_rows == 3
    assert new.load_table("brz_x.empty").metadata == empty.metadata
    back.append(_rows(1))  # it is a normal table again
    assert new.load_table("gld_x.prices").scan().to_arrow().num_rows == 10


def test_a_scan_changes_nothing(lake):
    lake.table("gld_x.prices")
    before = {o.uri: (o.mtime_ms, o.size) for o in LocalStore().list(lake.root)}
    report = lake.scan()
    assert [f.name for f in report.usable] == ["gld_x.prices"] and report.registered == []
    assert {o.uri: (o.mtime_ms, o.size) for o in LocalStore().list(lake.root)} == before


def test_tables_in_the_catalog_are_left_alone(lake):
    lake.table("gld_x.prices")
    lake.table("gld_x.sizes")
    report = lake.scan(known={"gld_x.prices", "gld_x.made_elsewhere"})
    assert report.known == 1 and [f.name for f in report.found] == ["gld_x.sizes"]
    # made between the look and the change: the catalog keeps what it has
    new = lake.catalog("new")
    new.create_namespace("gld_x")
    mine = new.create_table("gld_x.sizes", schema=SCHEMA, location=f"file://{lake.tmp}/other/sizes")
    rebuild.register(report, new)
    assert report.registered == [] and "in the meantime" in report.found[0].notes[0]
    assert new.load_table("gld_x.sizes").metadata.table_uuid == mine.metadata.table_uuid


def test_only_and_skip_name_schemas_or_tables(lake):
    for name in ("brz_x.a", "gld_x.a", "gld_x.b"):
        lake.table(name, times=1)
    assert list(_by_name(lake.scan(only=["gld_x"]))) == ["gld_x.a", "gld_x.b"]
    assert list(_by_name(lake.scan(only=["gld_x", "brz_x.a"], skip=["gld_x.b"]))) == ["brz_x.a", "gld_x.a"]
    assert list(_by_name(lake.scan(skip=["gld_x"]))) == ["brz_x.a"]


def test_a_table_made_again_under_its_name_is_the_newer_one(lake):
    lake.table("gld_x.prices", times=6)  # its files have higher numbers than those of the next one
    lake.old.drop_table("gld_x.prices")
    again = lake.table("gld_x.prices", rows=5, times=1)
    found = _by_name(lake.scan())["gld_x.prices"]
    assert found.metadata.uuid == str(again.metadata.table_uuid)
    assert found.metadata.uri == rebuild.norm(again.metadata_location)
    assert found.notes == ["an older table of this name was deleted; the newer one is used"]


def _folder(lake: Lake, name: str) -> Path:
    return lake.tmp / "wh" / name.replace(".", "/") / "metadata"


def _newest_file(lake: Lake, name: str) -> Path:
    return Path(lake.old.load_table(name).metadata_location.removeprefix("file://"))


def test_a_write_that_lost_against_another_one_is_reported(lake):
    lake.table("gld_x.prices", times=3)
    current = _newest_file(lake, "gld_x.prices")
    d = json.loads(current.read_text())
    d["last-updated-ms"] -= 1
    (current.parent / "00003-lost.metadata.json").write_text(json.dumps(d))
    found = _by_name(lake.scan())["gld_x.prices"]
    assert found.metadata.uri == f"file://{current}" and "two last versions" in found.notes[0]
    lake.old.load_table("gld_x.prices").append(_rows(1))  # the winner went on: no doubt any more
    assert _by_name(lake.scan())["gld_x.prices"].notes == []


def test_tables_that_can_not_be_used_say_why(lake):
    for name in ("gld_x.cut", "gld_x.emptied", "gld_x.moved", "gld_x.good"):
        lake.table(name, times=1)
    for f in _folder(lake, "gld_x.cut").glob("*.metadata.json"):
        f.write_text(f.read_text()[:100])
    for f in _folder(lake, "gld_x.emptied").glob("snap-*.avro"):
        f.unlink()
    (lake.tmp / "wh" / "gld_x" / "moved").rename(lake.tmp / "wh" / "gld_x" / "renamed")
    view = lake.tmp / "wh" / "gld_x" / "view" / "metadata"
    view.mkdir(parents=True)
    (view / "00000-a.metadata.json").write_text(json.dumps({"view-uuid": "v", "location": "x"}))
    report = lake.scan()
    problems = {f.name: f.problem for f in report.found}
    assert problems == {
        "gld_x.cut": "no readable metadata of a table",
        "gld_x.emptied": "its data was deleted",
        "gld_x.good": None,
        "gld_x.renamed": f"its metadata names another place: {lake.root}/gld_x/moved",
        "gld_x.view": "no readable metadata of a table",
    }
    assert rebuild.register(report, lake.catalog("new")).registered == ["gld_x.good"]


def test_the_last_version_is_used_when_a_later_file_is_cut_off(lake):
    lake.table("gld_x.prices", times=2)
    current = _newest_file(lake, "gld_x.prices")
    (current.parent / "00009-cut.metadata.json").write_bytes(current.read_bytes()[:200])
    found = _by_name(lake.scan())["gld_x.prices"]
    assert found.metadata.uri == f"file://{current}" and found.notes == ["1 metadata files could not be read"]


def test_compressed_metadata_is_read(lake):
    t = lake.table("gld_x.prices", times=1)
    m = rebuild.parse("u", gzip.compress(_newest_file(lake, "gld_x.prices").read_bytes()))
    assert m.uuid == str(t.metadata.table_uuid) and m.columns == 2 and m.snapshots == 1


def test_one_refusal_does_not_stop_the_others(lake, monkeypatch):
    lake.table("gld_x.a", times=1)
    lake.table("gld_x.b", times=1)
    new = lake.catalog("new")
    real = new.register_table
    monkeypatch.setattr(new, "register_table", lambda n, u: real(n, u) if n != "gld_x.a" else 1 / 0)
    report = rebuild.register(lake.scan(), new)
    assert report.registered == ["gld_x.b"] and report.refused == ["gld_x.a"]
    text = rebuild.format_reports([report], applied=True)
    assert "SKIPPED    gld_x.a  (the catalog refused it" in text and "REGISTERED gld_x.b" in text


def test_files_of_other_folders_are_not_tables():
    root = "s3://b/warehouse/lakehouse"
    uris = [
        f"{root}/gld_x/prices/metadata/00001-a.metadata.json",
        f"{root.replace('s3', 's3a', 1)}/gld_x/prices/metadata/00002-b.metadata.json",
        f"{root}/gld_x/prices/data/x.parquet",
        f"{root}/gld_x/metadata/00001-a.metadata.json",
        "s3://b/warehouse/lakehouse_dev/gld_x/prices/metadata/00001-a.metadata.json",
    ]
    assert {k: len(v) for k, v in rebuild.table_files(uris, root).items()} == {"gld_x.prices": 2}


class FakeAdmin:
    def __init__(self, catalogs, principals=None):
        self.catalogs, self.principals = set(catalogs), principals or {}

    def get_catalog(self, name):
        return {"name": name} if name in self.catalogs else None

    def principal_client_ids(self):
        return self.principals


@pytest.fixture
def platform(lake, control_db, monkeypatch):
    """The command itself, on local files: Polaris is replaced by SQLite catalogs."""
    from openlakehouse import maintenance
    from openlakehouse.config import Settings
    from openlakehouse.lakehouse import catalog, polaris, restricted

    calls: list = []
    admin = FakeAdmin(["lakehouse", "lakehouse_dev", "lakehouse_test"], {"olh_u_1": "same", "olh_u_2": "new"})
    monkeypatch.setattr(Settings, "warehouse_location_for", lambda self, env="prod": f"file://{lake.tmp}/wh_{env}")
    monkeypatch.setattr(polaris, "PolarisAdmin", lambda s=None: admin)
    monkeypatch.setattr(polaris, "bootstrap_lakehouse", lambda s=None: calls.append("bootstrap"))
    monkeypatch.setattr(restricted, "sync", lambda a, force=False: calls.append(("restricted", force)))
    monkeypatch.setattr(catalog, "get_catalog", lambda access, env="prod": lake.catalog(f"new_{env}"))

    class Store(LocalStore):
        class fs:  # noqa: N801
            @staticmethod
            def open_input_file(uri):
                return open(uri.removeprefix("file://"), "rb")

    monkeypatch.setattr(maintenance, "S3Store", Store)
    for env in ("prod", "dev"):
        lake.root = f"file://{lake.tmp}/wh_{env}"
        lake.old = lake.catalog(f"old_{env}")
        lake.table("gld_x.prices", rows=2 if env == "prod" else 1)
    return calls, admin


def _main(capsys, *argv) -> str:
    from openlakehouse import cli

    cli.main(["rebuild-catalog", *argv])
    return capsys.readouterr().out


def test_the_command_lists_first_and_registers_with_apply(lake, platform, capsys):
    from openlakehouse import db
    from sqlalchemy import select

    calls, _ = platform
    with db.session_scope() as s:
        for i, client in ((1, "same"), (2, "old"), (3, "gone")):
            s.add(
                db.CatalogPrincipal(
                    owner_id=str(i),
                    owner_name=f"u{i}",
                    principal=f"olh_u_{i}",
                    client_id=client,
                    secret_encrypted="",
                    roles="",
                )
            )
        s.commit()
    out = _main(capsys)
    assert "prod: 0 tables are fine, 1 are not in the catalog" in out and "--apply" in out and "MISSING" in out
    assert calls == [] and lake.catalog("new_prod").list_namespaces() == []

    out = _main(capsys, "--apply", "--environment", "prod")
    assert "REGISTERED gld_x.prices  (2 columns, 2 snapshots)" in out and "dev:" not in out
    assert calls == ["bootstrap", ("restricted", True)]
    assert lake.catalog("new_prod").load_table("gld_x.prices").scan().to_arrow().num_rows == 4
    assert lake.catalog("new_dev").list_namespaces() == []
    with db.session_scope() as s:
        assert [r.owner_id for r in s.scalars(select(db.CatalogPrincipal))] == ["1"]
        event = s.scalars(select(db.AuditEvent).where(db.AuditEvent.action == "catalog.rebuild")).one()
        assert event.resource == "lakehouse" and event.detail == "1 tables registered, 2 sign-ins renewed"

    out = _main(capsys, "--apply")  # again, now for all: only what is missing
    assert "prod: 1 tables are fine, 0 are not" in out and "dev: 0 tables are fine, 1 are not" in out


def test_the_command_works_before_the_catalog_was_set_up(platform, capsys):
    platform[1].catalogs.clear()
    assert "prod: 0 tables are fine, 1 are not in the catalog" in _main(capsys)


def test_the_command_refuses_an_unknown_environment_and_fails_when_the_catalog_does(
    lake, platform, capsys, monkeypatch
):
    with pytest.raises(SystemExit, match="unknown environment"):
        _main(capsys, "--apply", "--environment", "staging")
    assert platform[0] == []
    monkeypatch.setattr(SqlCatalog, "register_table", lambda *a: 1 / 0)
    with pytest.raises(SystemExit) as e:
        _main(capsys, "--apply", "--environment", "prod")
    assert e.value.code == 1


def test_a_schema_gets_its_lost_comment_back(lake):
    cat = lake.old
    ensure_namespace(cat, "gld_x", {"comment": "Gold: prices"})
    ensure_namespace(cat, "gld_x", {"comment": "another"})
    assert cat.load_namespace_properties("gld_x")["comment"] == "Gold: prices"
    cat.create_namespace("gld_y")
    ensure_namespace(cat, "gld_y")
    ensure_namespace(cat, "gld_y", {"comment": "Gold: sizes"})
    assert cat.load_namespace_properties("gld_y")["comment"] == "Gold: sizes"
