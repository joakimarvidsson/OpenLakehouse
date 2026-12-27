"""Pandera data contracts of the elections tables (ADR-0011). Rows that break a rule are set aside before, so a failure
here is a mistake in the pipeline, and it stops the run."""

from __future__ import annotations

from openlakehouse.quality import pa

from .source import FIRST_CYCLE
from .transforms import DEMOCRATIC, OFFICES, OTHER, REPUBLICAN, SUPPORT

_CYCLE = pa.Column(
    None, [pa.Check.in_range(FIRST_CYCLE, 2100), pa.Check(lambda c: c % 2 == 0, name="even year")], nullable=False
)
_ID = pa.Column(str, pa.Check.str_matches(r"^[HSP][0-9A-Z]{8}$"), nullable=False)
_COMMITTEE = pa.Column(str, pa.Check.str_matches(r"^C[0-9]{8}$"), nullable=False)
_OFFICE = pa.Column(str, pa.Check.isin(list(OFFICES.values())), nullable=False)
_GROUP = pa.Column(str, pa.Check.isin([DEMOCRATIC, REPUBLICAN, OTHER]), nullable=False)
_STATE = pa.Column(str, pa.Check.str_matches(r"^[A-Z]{2}$"), nullable=True)
_NAME = pa.Column(str, nullable=False)

CANDIDATE = pa.DataFrameSchema(
    {"candidate_id": _ID, "candidate": _NAME, "office": _OFFICE, "party_group": _GROUP, "state_code": _STATE},
    unique=["candidate_id"],
)
COMMITTEE = pa.DataFrameSchema({"committee_id": _COMMITTEE, "committee": _NAME}, unique=["committee_id"])
CANDIDATE_CYCLE = pa.DataFrameSchema(
    {"candidate_id": _ID, "cycle": _CYCLE, "office": _OFFICE, "state_code": _STATE}, unique=["candidate_id", "cycle"]
)
COMMITTEE_CYCLE = pa.DataFrameSchema({"committee_id": _COMMITTEE, "cycle": _CYCLE}, unique=["committee_id", "cycle"])
SUPPORT_CYCLE = pa.DataFrameSchema(
    {
        "cycle": _CYCLE,
        "committee_id": _COMMITTEE,
        "candidate_id": _ID,
        "kind": pa.Column(str, pa.Check.isin(sorted(set(SUPPORT.values()))), nullable=False),
    }
)
RACE_CYCLE = pa.DataFrameSchema(
    {"cycle": _CYCLE, "race": _NAME, "office": _OFFICE, "candidates": pa.Column(None, pa.Check.ge(1))},
    unique=["cycle", "race"],
)
PARTY_CYCLE = pa.DataFrameSchema(
    {"cycle": _CYCLE, "office": _OFFICE, "party_group": _GROUP}, unique=["cycle", "office", "party_group"]
)
CYCLE = pa.DataFrameSchema({"cycle": _CYCLE, "receipts_usd": pa.Column(float, pa.Check.gt(0))}, unique=["cycle"])
OUTSIDE_MONTH = pa.DataFrameSchema(
    {"month": pa.Column(None, nullable=False), "cycle": _CYCLE, "office": _OFFICE, "party_group": _GROUP},
    unique=["month", "cycle", "office", "party_group"],
)
