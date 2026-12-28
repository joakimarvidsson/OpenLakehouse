"""Pandera data contracts of the occupations tables (ADR-0011). A failure stops the run, and Gold stays as it was."""

from __future__ import annotations

from openlakehouse.quality import pa

from .names import GROUPS, KINDS

_CODE = pa.Column(str, pa.Check.str_matches(r"^\d\d-\d{4}\.\d\d$"), nullable=False)
_NAME = pa.Column(str, nullable=False)
_GROUP = pa.Column(str, pa.Check.isin(list(GROUPS.values())), nullable=False)
_PCT = pa.Column(None, pa.Check.in_range(0, 100.5), nullable=True)
_ROBOT = pa.Column(None, pa.Check.in_range(0, 3), nullable=True)

OCCUPATION = pa.DataFrameSchema(
    {"occupation_code": _CODE, "occupation": _NAME, "occupation_group": _GROUP}, unique=["occupation_code"]
)
SKILL = pa.DataFrameSchema(
    {"skill_id": _NAME, "skill": _NAME, "kind": pa.Column(str, pa.Check.isin(set(KINDS.values())), nullable=False)},
    unique=["skill_id"],
)
FACT = pa.DataFrameSchema(
    {
        "occupation_code": _CODE,
        "occupation": _NAME,
        "occupation_group": _GROUP,
        "ai_exposure_pct": _PCT,
        "robot_exposure": _ROBOT,
        "bachelor_or_more_pct": _PCT,
    },
    unique=["occupation_code"],
)
SKILL_FACT = pa.DataFrameSchema(
    {
        "occupation_code": _CODE,
        "skill_id": _NAME,
        "importance": pa.Column(float, pa.Check.in_range(1, 5), nullable=False),
        "level": pa.Column(float, pa.Check.in_range(0, 7), nullable=True),
    },
    unique=["occupation_code", "skill_id"],
)
TASK = pa.DataFrameSchema(
    {
        "occupation_code": _CODE,
        "task_id": pa.Column(None, pa.Check.gt(0), nullable=False),
        "task": _NAME,
        "importance": pa.Column(None, pa.Check.in_range(1, 5), nullable=True),
        "ai_coverage_pct": _PCT,
    },
    unique=["occupation_code", "task_id"],
)
SOFTWARE = pa.DataFrameSchema({"occupation_code": _CODE, "software": _NAME}, unique=["occupation_code", "software"])
RELATED = pa.DataFrameSchema(
    {"occupation_code": _CODE, "related_code": _CODE, "related_occupation": _NAME},
    unique=["occupation_code", "related_code"],
)
TITLE = pa.DataFrameSchema({"job_title": _NAME, "occupation_code": _CODE}, unique=["job_title", "occupation_code"])
GROUP = pa.DataFrameSchema(
    {"occupation_group": _GROUP, "ai_exposure_pct": _PCT, "robot_exposure": _ROBOT}, unique=["occupation_group"]
)
