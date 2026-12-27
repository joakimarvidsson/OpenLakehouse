"""Rows are fitted to a table by the names of the columns, and nothing is lost without a word."""

from __future__ import annotations

import pyarrow as pa
import pytest
from openlakehouse.lakehouse.tables import conform
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.schema import Schema
from pyiceberg.types import LongType, NestedField, StringType


@pytest.fixture
def table(tmp_path):
    catalog = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}")
    catalog.create_namespace("s")
    return catalog.create_table(
        "s.t", Schema(NestedField(1, "id", StringType(), required=True), NestedField(2, "jobs", LongType()))
    )


def test_columns_are_put_in_order_and_cast(table):
    rows = conform(pa.table({"jobs": pa.array([1], pa.int32()), "id": ["a"]}), table)
    assert rows.to_pylist() == [{"id": "a", "jobs": 1}] and rows.schema.field("jobs").type == pa.int64()


def test_a_column_that_may_be_empty_can_lack(table):
    assert conform(pa.table({"id": ["a"]}), table).to_pylist() == [{"id": "a", "jobs": None}]


def test_a_column_that_must_be_there_cannot_lack(table):
    with pytest.raises(ValueError, match="column 'id' missing"):
        conform(pa.table({"jobs": [1]}), table)


def test_a_column_under_another_name_is_said(table):
    """The Census Bureau writes the header of one year in capital letters."""
    with pytest.raises(ValueError, match="has 'JOBS', which the table does not know, and lacks 'jobs'"):
        conform(pa.table({"id": ["a"], "JOBS": [1]}), table)


def test_columns_that_the_table_does_not_need_are_left_out(table):
    assert conform(pa.table({"id": ["a"], "jobs": [1], "note": ["x"]}), table).column_names == ["id", "jobs"]
