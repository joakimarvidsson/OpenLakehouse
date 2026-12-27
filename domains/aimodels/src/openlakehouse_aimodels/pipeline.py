"""AI models pipeline: how good models are, who makes them, and the chips, data centers and money behind them
→ Bronze → Silver → Gold (ADR-0194). The data is from Epoch AI, free to use with credit (CC BY 4.0).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_ai.rows_raw``   every row of every file, as delivered
* ``slv_ai.*``   one table for each subject, with types
* ``gld_ai.dim_model``, ``dim_organization``, ``dim_hardware``, ``dim_benchmark``, ``dim_company``
* ``gld_ai.dim_data_center``, ``fct_cluster``   where the computers are
* ``gld_ai.fct_model_organization``, ``fct_training``, ``fct_score``, ``fct_capability``, ``fct_frontier_month``
* ``gld_ai.fct_country_year``, ``fct_data_center_step``, ``fct_data_center_month``, ``fct_chip_quarter``
* ``gld_ai.fct_company_report``
"""

from __future__ import annotations

import datetime as dt
import json
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.config import get_settings
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import (
    DataQualityError,
    Headline,
    Join,
    Pipeline,
    Refresh,
    Step,
    StepContext,
    StepOutcome,
)
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    ListType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import countries, rules, source
from . import transforms as sql

RAW = "brz_ai.rows_raw"
SILVER = {name: f"slv_ai.{name}" for name in sql.SILVER_SQL}
MODEL, ORGANIZATION, HARDWARE, BENCHMARK, COMPANY, DATA_CENTER = (
    f"gld_ai.dim_{n}" for n in ("model", "organization", "hardware", "benchmark", "company", "data_center")
)
(
    CLUSTER,
    MODEL_ORGANIZATION,
    TRAINING,
    SCORE,
    CAPABILITY,
    FRONTIER,
    COUNTRY_YEAR,
    DATA_CENTER_STEP,
    DATA_CENTER_MONTH,
    CHIP_QUARTER,
    REPORT,
) = (
    f"gld_ai.fct_{n}"
    for n in (
        "cluster",
        "model_organization",
        "training",
        "score",
        "capability",
        "frontier_month",
        "country_year",
        "data_center_step",
        "data_center_month",
        "chip_quarter",
        "company_report",
    )
)
SOURCE = "https://epoch.ai/data"
CREDIT = "Source: Epoch AI, https://epoch.ai/data, CC BY 4.0. Changed: joined, renamed and counted"

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _BOOL, _DATE, _NUM = (
    StringType(),
    IntegerType(),
    LongType(),
    BooleanType(),
    DateType(),
    DoubleType(),
)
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


RAW_SCHEMA = _schema(
    [
        ("file", _TEXT, "File of Epoch AI"),
        ("row_number", _INT, "Row in the file"),
        ("record", _TEXT, "The row as JSON, as delivered, without names of people"),
        *_META,
    ]
)

_MODEL: Column = ("model", _TEXT, "Name of the model. Joins to dim_model")
_PUBLISHED: Column = ("published_on", _DATE, "Day on which it was published")
_ORGANIZATIONS: Column = ("organization", _TEXT, "Who made it, with commas between several")
_ORGANIZATION: Column = ("organization", _TEXT, "Company, university or institute. Joins to dim_organization")
_ACCESS: Column = (
    "access",
    _TEXT,
    "open: anybody can download the weights and run it. closed: only as a service or not at all. unknown",
)
_COUNTRY: list[Column] = [("country", _TEXT, "Country"), ("country_code", _TEXT, "Country, three letters (ISO 3166)")]
_NOTABLE: Column = ("is_notable", _BOOL, "Epoch AI sees it as notable: a record, much used, much cited or expensive")
_HARDWARE: Column = ("hardware", _TEXT, "Chip. Joins to dim_hardware. Empty where that has no such chip")
_COMPLETE: Column = ("is_complete", _BOOL, "False: the period is not over yet. Do not compare it with whole ones")
_BENCHMARK: Column = ("benchmark", _TEXT, "Test. Joins to dim_benchmark")
_DATA_CENTER: Column = ("data_center", _TEXT, "Name. Joins to dim_data_center")
_COMPANY: Column = ("company", _TEXT, "Company. Joins to dim_company")
_H100 = "Computing power, as the number of NVIDIA H100 chips that would have as much"
_COST_NOTE = "in billions of dollars of 2025, buildings and computers, an estimate of Epoch AI"
_POWER: list[Column] = [
    ("it_power_mw", _NUM, "Power of its computers in megawatts, an estimate. Never add months"),
    ("power_mw", _NUM, "Power of the whole site in megawatts, cooling included, an estimate. Never add months"),
    ("h100_equivalents", _NUM, _H100),
    ("cost_bn_usd", _NUM, f"Cost so far {_COST_NOTE}"),
]

GOLD: dict[str, tuple[Schema, str, Any, str]] = {
    ident: (_schema(columns, key=key), f"{comment}. {CREDIT}", rule, query)
    for ident, columns, key, comment, rule, query in (
        (
            MODEL,
            [
                _MODEL,
                _PUBLISHED,
                _ORGANIZATIONS,
                ("country", _TEXT, "Country of the first organization"),
                _COUNTRY[1],
                ("domain", _TEXT, "Main subject, such as Language, Vision or Biology"),
                ("all_domains", _TEXT, "All subjects, with commas between them"),
                ("tasks", _TEXT, "What it does, with ; between them"),
                _ACCESS,
                ("accessibility", _TEXT, "How people get it, such as API access or Open weights (non-commercial)"),
                ("code", _TEXT, "Whether the code of the training is open"),
                ("parameters", _LONG, "Number of parameters. Fewer need less memory: 10 billion fit in a laptop"),
                ("active_parameters", _LONG, "Parameters used for each word, where it is a mixture of experts"),
                ("capability_index", _NUM, "How able it is over all benchmarks. Higher is better. Empty: not measured"),
                ("capability_rank", _LONG, "Rank by the index among all models, 1 is the best"),
                ("rank_in_access", _LONG, "Rank among the open ones or among the closed ones"),
                _NOTABLE,
                ("is_frontier", _BOOL, "Used about as much computing power as any other at that time"),
                ("base_model", _TEXT, "Model that it was made from"),
                ("hugging_face_id", _TEXT, "Name of the maker on Hugging Face"),
                ("citations", _LONG, "How often its paper is cited"),
                ("confidence", _TEXT, "How sure Epoch AI is of the size and the training"),
                ("url", _TEXT, "Paper or announcement"),
            ],
            1,
            "AI models since 1950, one row each: who made it, when, for what, how large it is, whether anybody can "
            "download it, and how able it is",
            rules.MODEL,
            sql.DIM_MODEL_SQL,
        ),
        (
            ORGANIZATION,
            [
                _ORGANIZATION,
                *_COUNTRY,
                ("sector", _TEXT, "Industry, Academia, Government or Research collective"),
                ("models", _LONG, "Models that it made, alone or with others"),
                ("open_models", _LONG, "Those that anybody can download"),
                ("notable_models", _LONG, "Those that Epoch AI sees as notable"),
                ("first_model_on", _DATE, "Day of its first model"),
                ("newest_model_on", _DATE, "Day of its newest model"),
            ],
            1,
            "Companies, universities and institutes that made AI models",
            rules.ORGANIZATION,
            sql.ORGANIZATION_SQL,
        ),
        (
            MODEL_ORGANIZATION,
            [_MODEL, _ORGANIZATION, _PUBLISHED, _ACCESS, _NOTABLE],
            2,
            "Who made each model, one row for each organization. A model of three has three rows",
            rules.MODEL_ORGANIZATION,
            sql.MODEL_ORGANIZATION_SQL,
        ),
        (
            HARDWARE,
            [
                ("hardware", _TEXT, "Name of the chip"),
                ("manufacturer", _TEXT, "Company that designed it"),
                ("kind", _TEXT, "GPU, TPU and others"),
                ("released_on", _DATE, "Day from which it could be had"),
                ("price_usd", _NUM, "Price in dollars when it came out"),
                ("best_ops", _NUM, "Operations a second in its fastest number format"),
                ("fp32_flops", _NUM, "Operations a second with 32 bits"),
                ("fp16_flops", _NUM, "Operations a second with 16 bits, tensor cores"),
                ("int8_ops", _NUM, "Operations a second with whole numbers of 8 bits"),
                ("memory_gb", _NUM, "Memory in gigabytes"),
                ("memory_gb_per_s", _NUM, "Speed of the memory in gigabytes a second"),
                ("power_w", _NUM, "Power in watts"),
                ("foundry", _TEXT, "Company that makes it"),
                ("process_nm", _NUM, "Process in nanometers"),
                ("transistors_m", _NUM, "Transistors in millions"),
                ("ops_per_watt", _NUM, "Operations a second for each watt, in its fastest number format"),
                ("ops_per_usd", _NUM, "Operations a second for each dollar of the first price"),
                ("models_trained", _LONG, "Models in dim_model that were trained on it"),
                ("url", _TEXT, "Data sheet"),
            ],
            1,
            "Chips for AI since 2007 with speed, memory, power and price",
            rules.HARDWARE,
            sql.DIM_HARDWARE_SQL,
        ),
        (
            BENCHMARK,
            [
                ("benchmark", _TEXT, "Name of the test"),
                ("released_on", _DATE, "Day on which the test was published"),
                ("score_by_chance", _NUM, "Score of somebody who guesses"),
                ("best_possible_score", _NUM, "Score that is thought to be possible, because some questions are wrong"),
                ("replaced_by", _TEXT, "Newer version of the test"),
                ("best_score", _NUM, "Best score of all models, from 0 to 1"),
                ("best_model", _TEXT, "Model with the best score"),
                ("models", _LONG, "Models that took it"),
            ],
            1,
            "Tests that Epoch AI ran itself on AI models. Results of other projects are not in it",
            rules.BENCHMARK,
            sql.DIM_BENCHMARK_SQL,
        ),
        (
            SCORE,
            [
                _BENCHMARK,
                ("model_version", _TEXT, "Exact version and setting that was tested"),
                _MODEL,
                ("version", _TEXT, "Version as people read it"),
                ("effort", _TEXT, "How long it was allowed to think: none to max, or a number of tokens"),
                ("score", _NUM, "Share of the points, from 0 to 1"),
                ("standard_error", _NUM, "Standard error of the score. Two scores closer than two of it are alike"),
                ("tested_on", _DATE, "Day of the test"),
                ("rank", _LONG, "Rank in this test, 1 is the best"),
                _ACCESS,
            ],
            2,
            "Score of each version of a model in each test that Epoch AI ran itself. Compare scores only within a test",
            rules.SCORE,
            sql.SCORE_SQL,
        ),
        (
            CAPABILITY,
            [
                _MODEL,
                _PUBLISHED,
                _ORGANIZATIONS,
                _ACCESS,
                (
                    "capability_index",
                    _NUM,
                    "Epoch Capabilities Index: one number from many benchmarks. GPT-5 of August 2025 is 150",
                ),
                ("index_low", _NUM, "Lower end of the 90% range"),
                ("index_high", _NUM, "Upper end of the 90% range. Models whose ranges overlap may be equally able"),
                ("is_record", _BOOL, "Better than every model before it"),
                ("is_record_in_access", _BOOL, "Better than every open model before it, or every closed one"),
            ],
            1,
            "How able each language model is over all benchmarks, since 2023",
            rules.CAPABILITY,
            sql.CAPABILITY_FACT_SQL,
        ),
        (
            FRONTIER,
            [
                ("month", _DATE, "First day of the month"),
                ("access", _TEXT, "open or closed"),
                ("model", _TEXT, "Best model at the end of the month. Joins to dim_model"),
                _ORGANIZATIONS,
                ("capability_index", _NUM, "Its capability index"),
                (
                    "months_behind_closed",
                    _NUM,
                    "For open: months since the first closed model was as good. Empty for closed",
                ),
                _COMPLETE,
            ],
            2,
            "The best open and the best closed language model at the end of each month, and how many months open ones "
            "are behind",
            rules.FRONTIER_MONTH,
            sql.FRONTIER_MONTH_SQL,
        ),
        (
            TRAINING,
            [
                _MODEL,
                _PUBLISHED,
                _ORGANIZATIONS,
                ("compute_flop", _NUM, "Computing for the training, as a number of operations"),
                ("compute_low_flop", _NUM, "Lower end, where it is not sure"),
                ("compute_high_flop", _NUM, "Upper end, where it is not sure"),
                ("finetune_flop", _NUM, "Computing to change the model that it was made from"),
                ("estimation_method", _TEXT, "How the computing was estimated"),
                ("dataset_size", _NUM, "Size of the training data, for language in tokens"),
                ("training_hours", _NUM, "Hours that the training took"),
                _HARDWARE,
                ("all_hardware", _TEXT, "Chips as written, also those that dim_hardware does not have"),
                ("chips", _LONG, "Number of chips"),
                ("chip_hours", _NUM, "Chips times hours"),
                ("power_mw", _NUM, "Power for the training in megawatts"),
                ("cost_usd", _NUM, "Cost of the computing in dollars of 2023, without salaries"),
                ("confidence", _TEXT, "How sure Epoch AI is"),
            ],
            1,
            "What the training of each AI model took: computing, data, time, chips, power and money. Mostly estimates",
            rules.TRAINING,
            sql.TRAINING_SQL,
        ),
        (
            COUNTRY_YEAR,
            [
                ("country_code", _TEXT, "Country, three letters (ISO 3166)"),
                ("year", _INT, "Year"),
                ("country", _TEXT, "Country"),
                ("models", _LONG, "Models with a maker in this country"),
                ("open_models", _LONG, "Those that anybody can download"),
                ("notable_models", _LONG, "Those that Epoch AI sees as notable"),
                ("frontier_models", _LONG, "Those that used about as much computing as any other at that time"),
                ("largest_compute_flop", _NUM, "Computing of the largest training"),
                _COMPLETE,
            ],
            2,
            "AI models by country and year. A model from two countries counts in both: never add countries up",
            rules.COUNTRY_YEAR,
            sql.COUNTRY_YEAR_SQL,
        ),
        (
            DATA_CENTER,
            [
                ("data_center", _TEXT, "Name"),
                ("owner", _TEXT, "Owner"),
                ("owner_certainty", _TEXT, "How sure the owner is: confident, likely or speculative"),
                ("users", _TEXT, "Who computes there"),
                ("project", _TEXT, "Project that it is a part of, such as Stargate"),
                ("investors", _TEXT, "Investors"),
                ("energy_companies", _TEXT, "Who brings the power"),
                ("chip_types", _TEXT, "Chips that are there"),
                *_COUNTRY,
                ("state_code", _TEXT, "State of the USA, two letters"),
                ("address", _TEXT, "Address"),
                ("seen_on", _DATE, "Day of the newest look at it, often from a satellite"),
                ("status", _TEXT, "What was seen"),
                ("buildings", _NUM, "Buildings that work"),
                *_POWER,
                ("planned_power_mw", _NUM, "Power in megawatts when all that is planned is built"),
                ("planned_h100_equivalents", _NUM, "Computing power when all that is planned is built"),
            ],
            1,
            "The largest data centers for AI and where they are, as of today. Smaller ones are missing",
            rules.DATA_CENTER,
            sql.DIM_DATA_CENTER_SQL,
        ),
        (
            DATA_CENTER_STEP,
            [
                _DATA_CENTER,
                ("seen_on", _DATE, "Day"),
                ("status", _TEXT, "What was seen or is planned"),
                ("buildings", _NUM, "Buildings that work"),
                *_POWER,
                ("is_planned", _BOOL, "True: a plan for a day to come"),
            ],
            2,
            "How each data center for AI grew and will grow, one row for each look at it or plan",
            rules.DATA_CENTER_STEP,
            sql.DATA_CENTER_STEP_SQL,
        ),
        (
            DATA_CENTER_MONTH,
            [
                ("month", _DATE, "First day of the month"),
                ("data_centers", _LONG, "Data centers that work"),
                *_POWER,
                ("is_planned", _BOOL, "True: a month to come, from what is planned"),
            ],
            1,
            "Power, computing and cost of all data centers in dim_data_center together at the end of each month",
            rules.DATA_CENTER_MONTH,
            sql.DATA_CENTER_MONTH_SQL,
        ),
        (
            CLUSTER,
            [
                ("cluster", _TEXT, "Name"),
                ("owner", _TEXT, "Owner"),
                ("users", _TEXT, "Who computes there"),
                ("sector", _TEXT, "Private, Public or Public/Private"),
                ("certainty", _TEXT, "Confirmed or Likely"),
                *_COUNTRY,
                ("place", _TEXT, "Address or region"),
                ("latitude", _NUM, "Latitude"),
                ("longitude", _NUM, "Longitude. In China often only the middle of the country"),
                ("started_on", _DATE, "First day"),
                _HARDWARE,
                ("chip_type", _TEXT, "Chip as written"),
                ("chips", _LONG, "Number of chips"),
                ("h100_equivalents", _NUM, _H100),
                ("power_mw", _NUM, "Power in megawatts"),
                ("hardware_cost_usd", _NUM, "Cost of the computers in dollars, an estimate"),
            ],
            1,
            "AI supercomputers that work, with their place on the map, most of them from 2017 to 2025. Newer sites are "
            "in dim_data_center",
            rules.CLUSTER,
            sql.FCT_CLUSTER_SQL,
        ),
        (
            CHIP_QUARTER,
            [
                ("chip", _TEXT, "Chip as companies call it"),
                ("quarter", _DATE, "First day of the quarter"),
                ("designer", _TEXT, "Company that designed it"),
                _HARDWARE,
                ("chips", _LONG, "Chips sold or, for Google and Amazon, made for themselves"),
                ("chips_low", _LONG, "Lower end of the 90% range"),
                ("chips_high", _LONG, "Upper end of the 90% range"),
                ("h100_equivalents", _NUM, _H100),
                ("h100_low", _NUM, "Lower end of the 90% range"),
                ("h100_high", _NUM, "Upper end of the 90% range"),
                ("power_mw", _NUM, "Power of these chips in megawatts"),
                ("cost_usd", _NUM, "Their price in dollars, an estimate"),
                _COMPLETE,
            ],
            2,
            "AI chips by quarter since 2022, an estimate of Epoch AI with its range",
            rules.CHIP_QUARTER,
            sql.CHIP_QUARTER_SQL,
        ),
        (
            COMPANY,
            [
                ("company", _TEXT, "Company"),
                ("founded_on", _DATE, "Day of its founding"),
                ("equity_funding_usd", _NUM, "Money from investors so far in dollars"),
                ("yearly_revenue_usd", _NUM, "Newest revenue in dollars a year"),
                ("revenue_as_of", _DATE, "Day for which that revenue is"),
                ("staff", _LONG, "Newest number of people"),
                ("valuation_usd", _NUM, "Value at the newest round of funding in dollars"),
            ],
            1,
            "Companies that make the largest AI models",
            rules.COMPANY,
            sql.DIM_COMPANY_SQL,
        ),
        (
            REPORT,
            [
                _COMPANY,
                ("measure", _TEXT, "yearly_revenue, staff, active_users, tokens_per_day, funding or valuation"),
                ("reported_for", _DATE, "Day for which the number is"),
                ("report_no", _LONG, "Number among reports for the same day"),
                ("value", _NUM, "Number"),
                ("unit", _TEXT, "USD, people, tokens, or users monthly, weekly or daily: never compare these"),
                ("detail", _TEXT, "Product, part of the company or kind of funding. Full company: all of it"),
                ("confidence", _TEXT, "How sure Epoch AI is"),
                ("url", _TEXT, "Where it was reported"),
            ],
            4,
            "What companies or newspapers reported about the revenue, staff, users and funding of AI companies",
            rules.REPORT,
            sql.REPORT_SQL,
        ),
    )
}


# ---------------------------------------------------------------------------------------------- steps
def _country_names() -> pa.Table:
    known = [
        {"theirs": theirs, "country": countries.NAMES.get(theirs, theirs), "country_code": code}
        for theirs, code in countries.CODES.items()
    ]
    return pa.Table.from_pylist(
        known + [{"theirs": c, "country": c, "country_code": None} for c in sorted(countries.NO_COUNTRY)]
    )


def ingest(ctx: StepContext, transport: Any = None, wait_s: float = 1.0) -> StepOutcome:
    ensure_namespace(ctx.catalog, "brz_ai", {"comment": f"Bronze: AI models, chips and data centers. {CREDIT}"})
    stamps = {"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)}
    rows = []
    with source.client(transport) as http:
        for file, found in source.tables(http, get_settings().epoch_url.rstrip("/"), wait_s):
            rows += [
                {"file": file, "row_number": i, "record": json.dumps(r, ensure_ascii=False), **stamps}
                for i, r in enumerate(found, 1)
            ]
            ctx.log(f"{file}: {len(found)} rows")
    tbl = ensure_table(ctx.catalog, RAW, RAW_SCHEMA, properties={"comment": f"As delivered. {CREDIT}"})
    # All files at once: they name each other's models and chips.
    tbl.overwrite(conform(pa.Table.from_pylist(rows), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([SOURCE], [RAW])
    return StepOutcome(
        rows_in=len(rows), rows_out=len(rows), message=f"{len(rows)} rows of {len({r['file'] for r in rows})} files"
    )


def _iceberg(kind: pa.DataType) -> Any:
    if pa.types.is_list(kind):
        return ListType(100, _TEXT, element_required=False)
    known = {pa.date32(): _DATE, pa.bool_(): _BOOL, pa.float64(): _NUM, pa.int64(): _LONG}
    return known.get(kind, _TEXT)


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_ai", {"comment": f"Silver: AI models, chips and data centers. {CREDIT}"})
    con = duckdb.connect()
    con.register("raw", ctx.sql(f"SELECT file, row_number, record FROM {_t(RAW)}"))  # noqa: S608
    con.execute("CREATE TABLE rows_raw AS SELECT file, row_number, record::JSON AS record FROM raw")
    con.register("country_names", _country_names())
    ready = {}
    for name, query in sql.SILVER_SQL.items():
        ready[name] = con.sql(
            f"SELECT *, $_batch_id AS _batch_id, $_ingested_at AS _ingested_at FROM ({query})",  # noqa: S608
            params={"_batch_id": ctx.run_id, "_ingested_at": dt.datetime.now(dt.UTC)},
        ).to_arrow_table()
        con.register(name, ready[name])
    lost = sorted(
        c
        for (c,) in con.sql(
            "SELECT DISTINCT c FROM (SELECT unnest(countries) AS c FROM models) "
            "WHERE c NOT IN (SELECT theirs FROM country_names)"
        ).fetchall()
    )
    ctx.quality(SILVER["models"], "every country is known", not lost, lost, "none", warn_only=True)
    ((tested, named),) = con.sql("SELECT count(*), count(model) FROM scores").fetchall()
    if not ctx.quality(SILVER["scores"], "every score belongs to a model", tested == named, named, tested):
        raise DataQualityError(f"{tested - named} of {tested} scores belong to no model")
    comments = {
        "models": "AI models",
        "hardware": "Chips for AI",
        "clusters": "AI supercomputers",
        "data_centers": "Data centers for AI",
        "timelines": "How each data center grew and will grow",
        "chips": "AI chips by quarter",
        "benchmarks": "Tests that Epoch AI ran itself",
        "scores": "Scores in these tests",
        "capability": "Epoch Capabilities Index",
        "companies": "AI companies",
        "reports": "What was reported about AI companies",
    }
    for name, data in ready.items():
        columns: list[Column] = [
            (f.name, _iceberg(f.type), f.name.replace("_", " ")) for f in data.schema if not f.name.startswith("_")
        ]
        tbl = ensure_table(
            ctx.catalog,
            SILVER[name],
            _schema([*columns, *_META]),
            properties={"comment": f"{comments[name]}. {CREDIT}"},
        )
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([RAW], list(SILVER.values()))
    n = sum(d.num_rows for d in ready.values())
    return StepOutcome(rows_in=n, rows_out=n, message=f"{ready['models'].num_rows} models, {tested} scores")


def build_gold(ctx: StepContext, today: dt.date | None = None) -> StepOutcome:
    today = today or dt.datetime.now(dt.UTC).date()
    ensure_namespace(ctx.catalog, "gld_ai", {"comment": f"Gold: AI models, chips, data centers. {CREDIT}"})
    con = duckdb.connect()
    con.register("country_names", _country_names())
    for name, ident in SILVER.items():
        con.register(name, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    ready = {}
    for ident, (_, _, rule, query) in GOLD.items():
        ready[ident] = con.sql(query, params={"today": today} if "$today" in query else None).to_arrow_table()
        validate(ctx, ident, rule, ready[ident])
    for ident, data in ready.items():
        schema, comment, _, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(SILVER.values()), list(GOLD))
    return StepOutcome(
        rows_in=ready[MODEL].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(MODEL).current_snapshot().snapshot_id,
        message=f"{ready[MODEL].num_rows} models, {ready[CAPABILITY].num_rows} of them measured, "
        f"{ready[DATA_CENTER].num_rows} data centers",
    )


pipeline = Pipeline(
    name="ai_models_medallion",
    title="AI models, chips and data centers: Bronze → Silver → Gold",
    description="Loads what Epoch AI knows about AI: 3,900 models with maker, size and whether anybody can download "
    "them, how able language models are, their scores in tests, what their training took, the chips, the largest data "
    "centers and supercomputers with their place, and what is reported about the companies. Free to use with credit.",
    domain="aimodels",
    example="Which open AI models with fewer than 40 billion parameters are the most capable?",
    params=[],
    refresh=Refresh("10 11 * * 1-5"),
    headlines=(
        Headline(
            "Capability of the best open AI model",
            FRONTIER,
            "capability_index",
            "month",
            "",
            "access = 'open' AND is_complete",
        ),
        Headline(
            "Power of the largest AI data centers", DATA_CENTER_MONTH, "power_mw", "month", "MW", "NOT is_planned"
        ),
    ),
    joins=(
        Join(MODEL_ORGANIZATION, MODEL, "model"),
        Join(MODEL_ORGANIZATION, ORGANIZATION, "organization"),
        Join(TRAINING, MODEL, "model"),
        Join(TRAINING, HARDWARE, "hardware"),
        Join(SCORE, MODEL, "model"),
        Join(SCORE, BENCHMARK, "benchmark"),
        Join(CAPABILITY, MODEL, "model"),
        Join(FRONTIER, MODEL, "model"),
        Join(DATA_CENTER_STEP, DATA_CENTER, "data_center"),
        Join(CHIP_QUARTER, HARDWARE, "hardware"),
        Join(CLUSTER, HARDWARE, "hardware"),
        Join(REPORT, COMPANY, "company"),
    ),
    topics=(
        "ai model",
        "ai models",
        "language model",
        "language models",
        "llm",
        "llms",
        "open model",
        "open models",
        "open weights",
        "benchmark",
        "benchmarks",
        "gpqa",
        "frontiermath",
        "training compute",
        "gpu",
        "gpus",
        "ai chips",
        "data center",
        "data centers",
        "supercomputer",
        "supercomputers",
        "openai",
        "anthropic",
        "deepseek",
        "mistral",
    ),
    steps=[
        Step("ingest", "Load the files of Epoch AI", ingest, [SOURCE], [RAW]),
        Step("refine", "Give models, chips and data centers types", refine, [RAW], list(SILVER.values())),
        Step("build_gold", "Join, rank and count", build_gold, list(SILVER.values()), list(GOLD)),
    ],
)
