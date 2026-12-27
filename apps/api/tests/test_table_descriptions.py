"""A new version of a pipeline improves the descriptions of its tables, never those of a person (ADR-0214)."""

from __future__ import annotations

import pyarrow as pa
import pytest
from openlakehouse.lakehouse.tables import DESCRIBED, ensure_table
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.schema import Schema
from pyiceberg.types import LongType, NestedField, StringType


def schema(jobs: str | None, county: str = "Name", *more: str) -> Schema:
    fields = [NestedField(1, "county", StringType(), doc=county), NestedField(2, "jobs", LongType(), doc=jobs)]
    return Schema(*fields, *(NestedField(3 + i, n, LongType(), doc=f"The {n}") for i, n in enumerate(more)))


@pytest.fixture
def catalog(tmp_path):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}")
    cat.create_namespace("s")
    return cat


def docs(tbl) -> dict[str, str | None]:
    return {f.name: f.doc for f in tbl.schema().fields}


def person(tbl, column: str, doc: str) -> None:
    """As ``PATCH /catalog/tables/.../docs`` does it."""
    with tbl.transaction() as tx, tx.update_schema() as us:
        us.update_column(column, doc=doc)


def test_better_descriptions_reach_a_table_that_is_there(catalog):
    tbl = ensure_table(catalog, "s.t", schema("Jobs"), properties={"comment": "Counties"})
    tbl.append(pa.table({"county": ["Cook"], "jobs": [5]}))
    tbl = ensure_table(catalog, "s.t", schema("Jobs in March", "Name", "pay"), properties={"comment": "US counties"})
    assert docs(tbl) == {"county": "Name", "jobs": "Jobs in March", "pay": "The pay"}
    assert tbl.properties["comment"] == "US counties"
    assert tbl.scan().to_arrow().to_pylist() == [{"county": "Cook", "jobs": 5, "pay": None}]
    # And once more.
    tbl = ensure_table(catalog, "s.t", schema("Jobs on 12 March"), properties={"comment": "Counties of the USA"})
    assert docs(tbl)["jobs"] == "Jobs on 12 March" and tbl.properties["comment"] == "Counties of the USA"


@pytest.mark.parametrize("theirs", ["Jobs without farms, ask Kim", ""])
def test_what_a_person_wrote_or_took_away_stays(catalog, theirs):
    ensure_table(catalog, "s.t", schema("Jobs"), properties={"comment": "Counties"})
    tbl = ensure_table(catalog, "s.t", schema("Jobs in March"), properties={"comment": "Counties"})
    person(tbl, "jobs", theirs)
    with catalog.load_table("s.t").transaction() as tx:
        tx.set_properties(comment="Our counties")
    tbl = ensure_table(catalog, "s.t", schema("Jobs on 12 March", "Its name"), properties={"comment": "US counties"})
    assert (docs(tbl)["jobs"] or "") == theirs and tbl.properties["comment"] == "Our counties"
    assert docs(tbl)["county"] == "Its name"


def test_a_table_of_an_earlier_version(catalog):
    """Nothing is noted there. The columns tell by what they began with, and the comment cannot tell, so it stays."""
    tbl = catalog.create_table("s.t", schema("Jobs"), properties={"comment": "Counties"})
    person(tbl, "county", "County, ask Kim")
    tbl = ensure_table(catalog, "s.t", schema("Jobs in March", "Its name"), properties={"comment": "US counties"})
    assert docs(tbl) == {"county": "County, ask Kim", "jobs": "Jobs in March"}
    assert tbl.properties["comment"] == "Counties"


def test_the_comment_of_an_earlier_version_is_noted_while_it_is_the_same(catalog):
    catalog.create_table("s.t", schema("Jobs"), properties={"comment": "Counties"})
    ensure_table(catalog, "s.t", schema("Jobs"), properties={"comment": "Counties"})
    tbl = ensure_table(catalog, "s.t", schema("Jobs"), properties={"comment": "US counties"})
    assert tbl.properties["comment"] == "US counties"


def test_nothing_is_written_when_nothing_is_new(catalog):
    ensure_table(catalog, "s.t", schema("Jobs"), properties={"comment": "Counties"})
    before = ensure_table(catalog, "s.t", schema("Jobs"), properties={"comment": "Counties"}).metadata_location
    assert ensure_table(catalog, "s.t", schema(None), properties={"comment": "Counties"}).metadata_location == before
    assert DESCRIBED in catalog.load_table("s.t").properties
