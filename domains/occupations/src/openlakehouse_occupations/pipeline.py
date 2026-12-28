"""What occupations are made of, and where AI and robots are used in them: O*NET and the Anthropic Economic Index →
Bronze → Silver → Gold (ADR-0253).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_occupations.*_raw``                      files as delivered
* ``slv_occupations.{occupation,skill,...}``     typed, with the AI use of each occupation and task beside it
* ``gld_occupations.dim_occupation``             1,016 occupations with a description
* ``gld_occupations.dim_skill``                  skills, knowledge, abilities and activities
* ``gld_occupations.fct_occupation``             one row for each occupation: AI, robots, education, top skills
* ``gld_occupations.fct_occupation_skill``       how important each skill is in each occupation
* ``gld_occupations.fct_occupation_task``        the tasks, and how much AI is used for them
* ``gld_occupations.fct_occupation_software``    programs that people use
* ``gld_occupations.fct_related_occupation``     occupations that are like another one
* ``gld_occupations.fct_job_title``              54,000 titles of jobs, and the occupation behind each
* ``gld_occupations.fct_occupation_group``       groups of occupations compared
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Join,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.pipelines.download import client
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DoubleType,
    IntegerType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql
from .names import EDUCATION, GROUPS, KINDS, PREPARATION

RAW = {name: f"brz_occupations.{name}_raw" for name in source.COLUMNS}
SILVER = {
    name: f"slv_occupations.{name}"
    for name in ("occupation", "skill", "task", "education", "software", "related", "title")
}
G = "gld_occupations"
OCCUPATION, SKILL, FACT = f"{G}.dim_occupation", f"{G}.dim_skill", f"{G}.fct_occupation"
SKILLS, TASKS, SOFTWARE = f"{G}.fct_occupation_skill", f"{G}.fct_occupation_task", f"{G}.fct_occupation_software"
RELATED, TITLES, BY_GROUP = f"{G}.fct_related_occupation", f"{G}.fct_job_title", f"{G}.fct_occupation_group"
SOURCES = ["https://www.onetcenter.org/database.html", "https://huggingface.co/datasets/Anthropic/EconomicIndex"]
CREDIT = (
    "This table includes information from the O*NET Database by the U.S. Department of Labor, Employment and Training "
    "Administration (USDOL/ETA), used under the CC BY 4.0 license. O*NET is a trademark of USDOL/ETA. OpenLakehouse "
    "has modified this information, and USDOL/ETA has not approved, endorsed or tested the modifications"
)
CREDIT_AI = "AI and robot exposure: Anthropic Economic Index, CC BY 4.0. They describe use, and do not predict jobs"

Column = tuple[str, Any, str]
_TEXT, _INT, _NUM, _YES = StringType(), IntegerType(), DoubleType(), BooleanType()
_META: list[Column] = [
    ("_batch_id", _TEXT, "Pipeline run that loaded it"),
    ("_ingested_at", TimestamptzType(), "When it was loaded (UTC)"),
]


def _schema(columns: list[Column], key: int = 0) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


def _t(ident: str) -> str:
    return f"lakehouse.{ident}"


RAW_SCHEMAS = {
    name: _schema(
        [
            ("version", _TEXT, "Version of the source"),
            ("file", _TEXT, "File it came from"),
            *((c, _TEXT, "As delivered") for c in columns),
            *_META,
        ]
    )
    for name, columns in source.COLUMNS.items()
}
_CODE: Column = ("occupation_code", _TEXT, "Occupation, such as 15-1252.00 (O*NET-SOC). Joins to dim_occupation")
_KEY: Column = (*_CODE[:2], "Occupation, such as 15-1252.00 (O*NET-SOC)")
_NAME: Column = ("occupation", _TEXT, "Name in the plural, such as Software Developers or Registered Nurses")
_GROUP: Column = ("occupation_group", _TEXT, f"One of {len(GROUPS)} groups, such as Computers and mathematics")
_SKILL_ID: Column = ("skill_id", _TEXT, "Skill. Joins to dim_skill")
_SKILL: Column = ("skill", _TEXT, "Name, such as Critical Thinking, Mathematics or Manual Dexterity")
_KIND: Column = ("kind", _TEXT, "Skill, Knowledge, Ability or Activity")
_IMPORTANCE: Column = ("importance", _NUM, "How important it is for the work: 1 not important to 5 extremely")
_LEVEL: Column = ("level", _NUM, "How much of it is needed: 0 to 7. Empty: not relevant in the occupation")
_UNCERTAIN: Column = ("is_uncertain", _YES, "The source advises caution: few people were asked, or they disagree")
_AI: Column = (
    "ai_exposure_pct",
    _NUM,
    "Where AI is used in this work today, 0 to 100: part of the working time that goes to tasks for which people use "
    "Claude at work. Tasks that it does alone count in full, tasks that it helps with count half. Usage of August and "
    "November 2025. Empty: not known",
)
_ROBOT: Column = (
    "robot_exposure",
    _NUM,
    "What robots can do of this work in 2026: 0 nothing, 1 all of it in a place built for robots, 2 in a building "
    "for people such as a hospital, 3 anywhere. Rated by an AI model from sources on the web. Empty: not known",
)
_CORE: Column = ("is_core", _YES, "Core task: most people in the occupation do it, and it is important")
_TASK: Column = ("task", _TEXT, "What people do, in one sentence")
_RELEVANCE: Column = ("relevance_pct", _NUM, "People in the occupation who do it, %")
_COVERAGE: Column = (
    "ai_coverage_pct",
    _NUM,
    "How much Claude is used for this task at work, 0 to 100. 0: too little to be seen. Empty: a new or changed task",
)
_SOFTWARE: Column = ("software", _TEXT, "Program, such as Microsoft Excel or Python")
_CATEGORY: Column = ("category", _TEXT, "Kind of program, such as Spreadsheet software")
_HOT: Column = ("is_hot", _YES, "Often in job postings of employers, over all occupations")
_DEMAND: Column = ("is_in_demand", _YES, "Often in job postings for this occupation")
_TITLE: Column = ("job_title", _TEXT, "Title of a job, such as Scrum Master")

SILVER_SCHEMAS = {
    "occupation": _schema(
        [
            _KEY,
            _NAME,
            ("description", _TEXT, "What people in it do"),
            _GROUP,
            ("job_zone", _INT, "How much preparation it needs, 1 to 5"),
            _AI,
            _ROBOT,
            *_META,
        ],
        key=1,
    ),
    "skill": _schema([_KEY, _SKILL_ID, _SKILL, _KIND, _IMPORTANCE, _LEVEL, _UNCERTAIN, *_META], key=2),
    "task": _schema([_KEY, ("task_id", _INT, "Task"), _TASK, _CORE, _IMPORTANCE, _RELEVANCE, _COVERAGE, *_META], key=2),
    "education": _schema(
        [
            _KEY,
            ("education_level", _INT, "Level, 1 less than high school to 12 after a doctoral degree"),
            ("share_pct", _NUM, "People who say that a new hire needs it, %"),
            *_META,
        ],
        key=2,
    ),
    "software": _schema([_KEY, _SOFTWARE, _CATEGORY, _HOT, _DEMAND, *_META], key=2),
    "related": _schema(
        [
            _KEY,
            ("related_code", _TEXT, "Occupation like it"),
            ("position", _INT, "1 is the most alike"),
            ("closeness", _TEXT, "Closest, Close or Further"),
            *_META,
        ],
        key=2,
    ),
    "title": _schema([_KEY, _TITLE, *_META], key=2),
}

# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}{'. ' + CREDIT_AI if has_ai else ''}", contract)
    for ident, columns, key, has_ai, comment, contract in (
        (
            OCCUPATION,
            [
                _KEY,
                _NAME,
                ("description", _TEXT, "What people in it do"),
                _GROUP,
                ("soc_code", _TEXT, "The six digits of the Standard Occupational Classification, such as 15-1252"),
            ],
            1,
            False,
            "Occupations in the United States, with what people in them do",
            rules.OCCUPATION,
        ),
        (
            SKILL,
            [
                (*_SKILL_ID[:2], "Skill: number in the O*NET content model"),
                _SKILL,
                _KIND,
                ("description", _TEXT, "What it means"),
            ],
            1,
            False,
            "Skills, knowledge, abilities and activities that occupations are described with",
            rules.SKILL,
        ),
        (
            FACT,
            [
                _CODE,
                _NAME,
                _GROUP,
                _AI,
                ("ai_exposure_rank", _INT, "1 is the occupation in which AI is used the most"),
                _ROBOT,
                ("robot_exposure_rank", _INT, "1 is the occupation of which robots can do the most"),
                ("tasks", _INT, "Tasks of the occupation"),
                ("ai_tasks", _INT, "Tasks for which people use Claude so much that it can be seen"),
                ("preparation", _TEXT, "Little or some, Medium, Considerable or Extensive"),
                ("typical_education", _TEXT, "What most people in it say that a new hire needs"),
                ("bachelor_or_more_pct", _NUM, "People who say that a new hire needs a bachelor's degree or more, %"),
                ("top_skills", _TEXT, "The five most important skills"),
                ("top_knowledge", _TEXT, "The five most important fields of knowledge"),
                ("in_demand_software", _TEXT, "Programs that job postings for it often ask for"),
            ],
            1,
            True,
            "One row for each occupation: how much AI is used in it, what robots can do of it, which education and "
            "skills it needs. For which jobs use AI the most, start here",
            rules.FACT,
        ),
        (
            SKILLS,
            [
                _CODE,
                _SKILL_ID,
                _NAME,
                _GROUP,
                _KIND,
                _SKILL,
                _IMPORTANCE,
                _LEVEL,
                ("rank_in_occupation", _INT, "1 is the most important of its kind in the occupation"),
                _UNCERTAIN,
            ],
            2,
            False,
            "How important each skill, field of knowledge, ability and activity is in each occupation. For which jobs "
            "need the most mathematics, filter skill and sort by level",
            rules.SKILL_FACT,
        ),
        (
            TASKS,
            [
                _CODE,
                ("task_id", _INT, "Task: number in O*NET"),
                _NAME,
                _GROUP,
                _TASK,
                _CORE,
                _IMPORTANCE,
                _RELEVANCE,
                _COVERAGE,
            ],
            2,
            True,
            "What people in each occupation do, task by task, and for which tasks AI is used",
            rules.TASK,
        ),
        (
            SOFTWARE,
            [_CODE, _SOFTWARE, _NAME, _GROUP, _CATEGORY, _HOT, _DEMAND],
            2,
            False,
            "Programs and programming languages that people use in each occupation",
            rules.SOFTWARE,
        ),
        (
            RELATED,
            [
                _CODE,
                ("related_code", _TEXT, "Occupation like it"),
                _NAME,
                ("related_occupation", _TEXT, "Name of the occupation like it"),
                ("related_group", _TEXT, "Its group"),
                ("position", _INT, "1 is the most alike"),
                ("closeness", _TEXT, "Closest, Close or Further"),
                (*_AI[:2], "AI exposure of the occupation, 0 to 100"),
                ("related_ai_exposure_pct", _NUM, "AI exposure of the occupation like it, 0 to 100"),
            ],
            2,
            True,
            "Occupations that are like another one in tasks and knowledge: where somebody can go from there",
            rules.RELATED,
        ),
        (
            TITLES,
            [_TITLE, _CODE, _NAME, _GROUP],
            2,
            False,
            "54,000 titles of jobs as people say them, and the occupation that each belongs to. When a job is not in "
            "dim_occupation, such as Scrum Master or Barista, look here",
            rules.TITLE,
        ),
        (
            BY_GROUP,
            [
                _GROUP,
                ("occupations", _INT, "Occupations in it"),
                (*_AI[:2], "AI exposure, mean of its occupations, each counted once, 0 to 100"),
                ("highest_ai_exposure_pct", _NUM, "The highest of its occupations"),
                ("most_exposed_occupation", _TEXT, "The occupation with the highest"),
                (*_ROBOT[:2], "Robot exposure, mean of its occupations, 0 to 3"),
                ("bachelor_or_more_pct", _NUM, "Need of a bachelor's degree or more, mean of its occupations, %"),
            ],
            1,
            True,
            "Groups of occupations compared: use of AI, robots and education",
            rules.GROUP,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _stamped(rows: pa.Table, run: str) -> pa.Table:
    now = pa.scalar(dt.datetime.now(dt.UTC), pa.timestamp("us", tz="UTC"))
    for name, value in (("_batch_id", run), ("_ingested_at", now)):
        rows = rows.append_column(name, pa.repeat(value, rows.num_rows))
    return rows


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    """Both sources have a version. One that is here is not downloaded again."""
    ensure_namespace(ctx.catalog, "brz_occupations", {"comment": f"Bronze: occupations, as delivered. {CREDIT}"})
    tables = {
        name: ensure_table(
            ctx.catalog, RAW[name], schema, properties={"comment": f"Rows as delivered. {CREDIT}. {CREDIT_AI}"}
        )
        for name, schema in RAW_SCHEMAS.items()
    }
    settings = get_settings()
    # The last table of each source is written last, so a version counts as loaded only when all of it is there
    done = {
        name: {r["version"] for r in ctx.sql(f"SELECT DISTINCT version FROM {_t(RAW[name])}").to_pylist()}  # noqa: S608
        for name in ("job_title", "robot_occupation")
    }
    parts: dict[str, pa.Table] = {}
    with client(transport) as http:
        version = source.newest(http, settings.occupations_url, settings.occupations_ai_url, wait_s)
        if version.onet not in done["job_title"]:
            parts |= source.read_onet(http, version, wait_s)
        if version.ai not in done["robot_occupation"]:
            parts |= source.read_ai(http, version, settings.occupations_ai_url, wait_s)
    for name, rows in parts.items():
        tables[name].overwrite(
            conform(_stamped(rows, ctx.run_id), tables[name]), snapshot_properties={"olh.run_id": ctx.run_id}
        )
    ctx.lineage(SOURCES, list(RAW.values()))
    total = sum(rows.num_rows for rows in parts.values())
    about = f"O*NET {version.onet} and AI use of {version.ai.replace('_', '-')}"
    if not parts:
        return StepOutcome(rows_in=0, rows_out=0, message=f"{about} are here already")
    return StepOutcome(rows_in=total, rows_out=total, message=f"{total:,} rows: {about}")


def _names(con: duckdb.DuckDBPyConnection) -> None:
    con.register("groups", pa.table({"group_code": list(GROUPS), "occupation_group": list(GROUPS.values())}))
    con.register("kinds", pa.table({"file": list(KINDS), "kind": list(KINDS.values())}))
    con.register("preparations", pa.table({"job_zone": list(PREPARATION), "preparation": list(PREPARATION.values())}))
    con.register("levels", pa.table({"education_level": list(EDUCATION), "education": list(EDUCATION.values())}))


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_occupations", {"comment": f"Silver: occupations, typed. {CREDIT}"})
    con = duckdb.connect()
    _names(con)
    for name, ident in RAW.items():
        con.register(f"{name}_raw", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    queries = {
        "occupation": sql.OCCUPATION_SQL,
        "skill": sql.SKILL_SQL,
        "task": sql.TASK_SQL,
        "education": sql.EDUCATION_SQL,
        "software": sql.SOFTWARE_SQL,
        "related": sql.RELATED_SQL,
        "title": sql.TITLE_SQL,
    }
    for name, query in queries.items():
        con.execute(f"CREATE TABLE {name} AS {query}")
    ((jobs, double, unnamed, used, tasks, matched),) = con.sql(
        "SELECT count(*), count(*) - count(DISTINCT occupation_code), "
        "count(*) FILTER (occupation IS NULL OR occupation_group IS NULL), count(ai_exposure_pct), "
        "(SELECT count(*) FROM task), (SELECT count(ai_coverage_pct) FROM task) FROM occupation"
    ).fetchall()
    ident = SILVER["occupation"]
    checks = [
        ctx.quality(ident, "each occupation is there once, with a name and a group", double + unnamed == 0),
        # Both sources go on with their own versions of the occupations and tasks
        ctx.quality(ident, "the AI use of most occupations is known", used >= 0.7 * jobs, used, jobs),
        ctx.quality(SILVER["task"], "the AI use of most tasks is known", matched >= 0.7 * tasks, matched, tasks),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{double} occupations are there twice, {unnamed} have no name or group, and the AI use is known for "
            f"{used} of {jobs} occupations and {matched} of {tasks} tasks"
        )
    total = 0
    for name, ident in SILVER.items():
        tbl = ensure_table(
            ctx.catalog, ident, SILVER_SCHEMAS[name], properties={"comment": f"{name.title()}, typed. {CREDIT}"}
        )
        rows = con.sql(f"SELECT * FROM {name} ORDER BY ALL").to_arrow_table()  # noqa: S608
        tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        total += rows.num_rows
    ctx.lineage(list(RAW.values()), list(SILVER.values()))
    return StepOutcome(rows_in=total, rows_out=total, message=f"{jobs:,} occupations with {tasks:,} tasks")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, G, {"comment": f"Gold: occupations, their skills, and AI in them. {CREDIT}"})
    con = duckdb.connect()
    _names(con)
    for name, ident in SILVER.items():
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    con.register("element_raw", ctx.sql(f"SELECT element_id, description FROM {_t(RAW['element'])}"))  # noqa: S608
    con.execute(f"CREATE TABLE fact AS {sql.FACT_SQL}")
    queries = {
        OCCUPATION: sql.DIM_SQL,
        SKILL: sql.DIM_SKILL_SQL,
        FACT: "SELECT * FROM fact",
        SKILLS: sql.SKILL_FACT_SQL,
        TASKS: sql.TASK_FACT_SQL,
        SOFTWARE: sql.SOFTWARE_FACT_SQL,
        RELATED: sql.RELATED_FACT_SQL,
        TITLES: sql.TITLE_FACT_SQL,
        BY_GROUP: sql.GROUP_FACT_SQL,
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER.values()), list(GOLD))
    n = sum(data.num_rows for data in ready.values())
    ((top, share),) = con.sql(
        "SELECT occupation, ai_exposure_pct FROM fact ORDER BY ai_exposure_pct DESC NULLS LAST, occupation LIMIT 1"
    ).fetchall()
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(FACT).current_snapshot().snapshot_id,
        message=f"{ready[FACT].num_rows:,} occupations. AI is used the most by {top}: {share:.0f} of 100",
    )


pipeline = Pipeline(
    name="occupations_medallion",
    title="Occupations and AI: Bronze → Silver → Gold",
    description="Loads O*NET, the description of 1,000 occupations by the US Department of Labor, and where AI and "
    "robots are used in them from the Anthropic Economic Index. Builds one row for each occupation with AI use, "
    "education and top skills, how important each skill is, 18,800 tasks with the AI use of each, software, "
    "occupations that are alike, 54,000 job titles and groups of occupations compared in Gold.",
    domain="occupations",
    example="Which occupations use AI the most?",
    refresh=Refresh("45 8 * * 3"),
    joins=(
        *(Join(t, OCCUPATION, "occupation_code") for t in (FACT, SKILLS, TASKS, SOFTWARE, RELATED, TITLES)),
        Join(SKILLS, SKILL, "skill_id"),
    ),
    topics=(
        "occupation",
        "occupations",
        "professions",
        "job titles",
        "jobs use ai",
        "ai in jobs",
        "ai at work",
        "ai exposure",
        "exposed to ai",
        "robots",
        "automation",
        "skills",
        "skill",
        "tasks of",
        "what does a nurse do",
        "work of a",
        "software developers",
        "which jobs need",
        "career",
        "careers",
    ),
    steps=[
        Step("ingest", "Download the versions that are new", ingest, SOURCES, list(RAW.values())),
        Step("refine", "Type them, and put the AI use beside", refine, list(RAW.values()), list(SILVER.values())),
        Step("gold", "Occupations, skills, tasks and groups", build_gold, list(SILVER.values()), list(GOLD)),
    ],
)
