"""What many tables look like (ADR-0206): asked for with the caller's rights every time, read again when changed."""

from __future__ import annotations

import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pyarrow as pa
import pytest
from openlakehouse.lakehouse import outline as outline_module
from openlakehouse.lakehouse.outline import outline, outlines
from pyiceberg.catalog.rest import RestCatalog
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.exceptions import ForbiddenError, NoSuchTableError


@pytest.fixture
def lake(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/w")
    cat.create_namespace("gld_farm")
    for name in ("fct_year", "dim_place"):
        rows = pa.table({"place": ["a", "b"], "harvest": [1.5, 2.5]})
        cat.create_table(f"gld_farm.{name}", rows.schema, properties={"comment": f"about {name}"}).append(rows)
    return cat


class Served:
    """The catalog of ``lake`` over HTTP as an Iceberg REST catalog that gives marks, as Polaris does."""

    def __init__(self, lake):
        self.lake, self.refused, self.marks = lake, set(), True
        self.asked: list[tuple[str, int, str | None]] = []
        me = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, status, body, **headers):
                raw = gzip.compress(json.dumps(body).encode()) if status != 304 else b""
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):  # noqa: N802
                path, who = self.path.split("?")[0].split("/v1/")[1], self.headers.get("X-Who", "")
                if path == "config":
                    return self.answer(200, {"defaults": {}, "overrides": {}})
                if path == "namespaces":
                    return self.answer(200, {"namespaces": [list(n) for n in me.lake.list_namespaces()]})
                _, ns, _, *rest = path.split("/")
                if not rest:
                    found = [{"namespace": list(t[:-1]), "name": t[-1]} for t in me.lake.list_tables(ns)]
                    return self.answer(200, {"identifiers": found})

                def out(status, body, **headers):
                    me.asked.append((rest[0], status, self.headers.get("X-Iceberg-Access-Delegation")))
                    self.answer(status, body, **headers)

                error = {"error": {"message": "no", "type": "X", "code": 0}}
                if who in me.refused:
                    return out(403, error)
                try:
                    t = me.lake.load_table(f"{ns}.{rest[0]}")
                except NoSuchTableError:
                    return out(404, error)
                mark = f'W/"{abs(hash(t.metadata_location))}"'
                if me.marks and self.headers.get("If-None-Match") == mark:
                    return out(304, None, ETag=mark)
                body = {"metadata-location": t.metadata_location, "metadata": json.loads(t.metadata.model_dump_json())}
                return out(200, body, **({"ETag": mark} if me.marks else {}))

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def client(self, who: str) -> RestCatalog:
        uri = f"http://127.0.0.1:{self.server.server_address[1]}"
        headers = {"header.X-Who": who, "header.X-Iceberg-Access-Delegation": "vended-credentials"}
        return RestCatalog(who, uri=uri, **headers)

    def statuses(self) -> list[int]:
        out = [status for _, status, _ in self.asked]
        self.asked.clear()
        return out


@pytest.fixture
def served(lake, monkeypatch):
    monkeypatch.setattr(outline_module, "_seen", {})
    s = Served(lake)
    yield s
    s.server.shutdown()


def test_a_table_that_did_not_change_is_not_sent_again(served, lake):
    cat = served.client("ana")
    first = outlines(cat)
    assert [(t.name, t.comment, t.total_records) for t in first] == [
        ("dim_place", "about dim_place", 2),
        ("fct_year", "about fct_year", 2),
    ]
    assert first[0].columns == (("place", "string", ""), ("harvest", "double", ""))
    assert served.asked and {delegated for *_, delegated in served.asked} == {None}  # no keys to the files
    assert served.statuses() == [200, 200]
    assert outlines(cat) == first
    assert served.statuses() == [304, 304]

    lake.load_table("gld_farm.fct_year").append(pa.table({"place": ["c"], "harvest": [3.0]}))
    with lake.load_table("gld_farm.fct_year").update_schema() as change:
        change.update_column("harvest", doc="in tonnes")
    again = {t.name: t for t in outlines(cat)}
    assert sorted(served.statuses()) == [200, 304]
    assert again["fct_year"].total_records == 3 and again["fct_year"].columns[1] == ("harvest", "double", "in tonnes")
    assert again["fct_year"].last_updated > first[1].last_updated


def test_what_one_person_saw_is_not_given_to_somebody_who_may_not(served):
    assert len(outlines(served.client("ana"))) == 2
    served.refused.add("vic")
    vic = served.client("vic")
    with pytest.raises(ForbiddenError):
        outline(vic, ("gld_farm", "fct_year"))
    assert outlines(vic) == []
    assert set(served.statuses()[2:]) == {403}
    assert len(outlines(served.client("eve"))) == 2 and served.statuses() == [304, 304]  # asked for each of them too


def test_a_table_that_is_gone_is_left_out(served, lake):
    cat = served.client("ana")
    outlines(cat)
    lake.drop_table("gld_farm.dim_place")
    names = [("gld_farm", "dim_place"), ("gld_farm", "fct_year")]
    assert [t.name for t in outlines(cat, names)] == ["fct_year"]


def test_a_catalog_without_marks_and_one_that_is_no_rest_catalog(served, lake):
    served.marks = False
    cat = served.client("ana")
    assert outlines(cat) == outlines(cat) and served.statuses() == [200] * 4
    assert outlines(lake) == outlines(cat)


def test_no_more_are_kept_than_allowed(served, monkeypatch):
    monkeypatch.setattr(outline_module, "_MOST", 1)
    outlines(served.client("ana"))
    assert len(outline_module._seen) == 1
