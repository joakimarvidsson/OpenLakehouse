"""Pandera data contracts of the regulations tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from . import transforms as sql

_KIND = pa.Column(str, pa.Check.isin(list(sql.KINDS)), nullable=False)
_YEAR = pa.Column(None, pa.Check.in_range(1994, 2100), nullable=False)
_COUNT = pa.Column(None, pa.Check.ge(0), nullable=False)
_TEXT = pa.Column(str, nullable=False)

AGENCY = pa.DataFrameSchema(
    {"agency_id": pa.Column(str, nullable=False, unique=True), "agency": _TEXT, "department": _TEXT}
)
KIND = pa.DataFrameSchema({"kind": pa.Column(str, nullable=False, unique=True), "title": _TEXT})
PRESIDENT = pa.DataFrameSchema(
    {"president": pa.Column(str, nullable=False, unique=True), "executive_orders": _COUNT},
)
DOCUMENT = pa.DataFrameSchema(
    {
        "document_id": pa.Column(str, nullable=False, unique=True),
        "kind": _KIND,
        "title": _TEXT,
        "pages": pa.Column(None, pa.Check.ge(0), nullable=True),
        "url": pa.Column(str, pa.Check.str_startswith("https://"), nullable=False),
    }
)
DOCUMENT_AGENCY = pa.DataFrameSchema(
    {"document_id": _TEXT, "agency_id": _TEXT, "kind": _KIND}, unique=["document_id", "agency_id"]
)
AGENCY_YEAR = pa.DataFrameSchema(
    {"agency_id": _TEXT, "year": _YEAR, "rules": _COUNT, "proposed_rules": _COUNT, "rule_pages": _COUNT},
    unique=["agency_id", "year"],
)
MONTH = pa.DataFrameSchema({"kind": _KIND, "documents": _COUNT}, unique=["month", "kind"])
PRESIDENT_YEAR = pa.DataFrameSchema(
    {"president": _TEXT, "year": _YEAR, "executive_orders": _COUNT}, unique=["president", "year"]
)
