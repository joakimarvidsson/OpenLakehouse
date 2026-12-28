"""What is in food: FoodData Central of the US Department of Agriculture → Bronze → Silver → Gold (ADR-0250).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_foods.{food,nutrient,portion}_raw``  as delivered
* ``slv_foods.{food,amount,portion}``        typed; each nutrient once for each food
* ``gld_foods.dim_nutrient``                 the nutrients, and how much an adult needs in a day
* ``gld_foods.dim_food_group``               groups of foods, such as Beef Products
* ``gld_foods.fct_food``                     one row for each food: energy, protein, vitamins, the usual portion
* ``gld_foods.fct_food_nutrient``            each nutrient of each food, for 100 g, a portion and 100 kcal
* ``gld_foods.fct_portion``                  what a cup, a slice or a piece of a food weighs
* ``gld_foods.fct_food_group``               the middle food of each group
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
from pyiceberg.expressions import In
from pyiceberg.schema import Schema
from pyiceberg.types import (
    BooleanType,
    DateType,
    DoubleType,
    IntegerType,
    LongType,
    NestedField,
    StringType,
    TimestamptzType,
)

from . import rules, source
from . import transforms as sql
from .names import COLUMNS, MISTAKES, NUTRIENTS, SETS

RAW = {kind: f"brz_foods.{kind}_raw" for kind in ("food", "nutrient", "portion")}
SILVER = {kind: f"slv_foods.{kind}" for kind in ("food", "amount", "portion")}
NUTRIENT, GROUP, FOOD = "gld_foods.dim_nutrient", "gld_foods.dim_food_group", "gld_foods.fct_food"
AMOUNT, PORTION, GROUPS = "gld_foods.fct_food_nutrient", "gld_foods.fct_portion", "gld_foods.fct_food_group"
SOURCE = "https://fdc.nal.usda.gov/"
CREDIT = (
    "Source: US Department of Agriculture, Agricultural Research Service, FoodData Central, public domain (CC0). Mean "
    "values of samples: a food in the shop can differ"
)

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM = StringType(), IntegerType(), LongType(), DoubleType()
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


_FILE: list[Column] = [
    ("file", _TEXT, "Archive it came from, with its date"),
    ("food_set", _TEXT, "foundation_food, sr_legacy_food or survey_fndds_food"),
    ("fdc_id", _TEXT, "Number of the food in FoodData Central"),
]
RAW_SCHEMAS = {
    "food": _schema(
        [
            *_FILE,
            ("description", _TEXT, "Name of the food"),
            ("category", _TEXT, "Group of foods"),
            ("published", _TEXT, "Day when it was published"),
            *_META,
        ]
    ),
    "nutrient": _schema(
        [
            *_FILE,
            ("nutrient_id", _TEXT, "Number of the nutrient"),
            ("amount", _TEXT, "Amount in 100 g"),
            *_META,
        ]
    ),
    "portion": _schema(
        [
            *_FILE,
            ("seq_num", _TEXT, "Order of the portions of a food"),
            ("amount", _TEXT, "How many of the unit"),
            ("unit", _TEXT, "Unit such as cup"),
            ("description", _TEXT, "Portion in words, in the survey"),
            ("modifier", _TEXT, "More words, or a code in the survey"),
            ("grams", _TEXT, "Weight in g"),
            *_META,
        ]
    ),
}
_FOOD_ID: Column = ("food_id", _LONG, "Food: number in FoodData Central")
_NUTRIENT_ID: Column = ("nutrient_id", _INT, "Nutrient. Joins to dim_nutrient")
_PORTION_NO: Column = ("portion_no", _INT, "First, second and so on of the food")
SILVER_SCHEMAS = {
    "food": _schema(
        [
            _FOOD_ID,
            ("food", _TEXT, "Name"),
            ("food_set", _TEXT, "Set of the source that it is from"),
            ("food_group", _TEXT, "Group of foods"),
            ("published_on", DateType(), "Day when it was published"),
            *_META,
        ],
        key=1,
    ),
    "amount": _schema(
        [_FOOD_ID, _NUTRIENT_ID, ("amount", _NUM, "Amount in 100 g, in the unit of the nutrient"), *_META], key=2
    ),
    "portion": _schema(
        [_FOOD_ID, _PORTION_NO, ("portion", _TEXT, "Portion"), ("grams", _NUM, "Weight in g"), *_META], key=2
    ),
}
_NAME: Column = ("food", _TEXT, "Name, from general to special, such as Cheese, cheddar")
_GROUP_ID: Column = ("food_group_id", _INT, "Group of foods. Joins to dim_food_group")
_GROUP: Column = ("food_group", _TEXT, "Group, such as Beef Products, or Pizza in the foods of the survey")
_SOURCE: Column = ("food_source", _TEXT, "; ".join(f"{name}: {about}" for name, about in SETS.values()))
_PORTION: Column = (
    "portion",
    _TEXT,
    "The usual portion: what people eat where the survey says it, and otherwise the first that the source names",
)
_PORTION_G: Column = ("portion_g", _NUM, "Weight of the usual portion, g")
_UNITS = {"kcal": "kcal", "g": "g", "mg": "mg", "ug": "µg"}


def _amount(column: str, nutrient: str) -> Column:
    return column, _NUM, f"{nutrient} in 100 g of the food, {_UNITS[column.rsplit('_', 1)[1]]}. Empty: not measured"


# Table: columns, how many are the key, comment, contract
GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            NUTRIENT,
            [
                ("nutrient_id", _INT, "Nutrient: number in the source"),
                ("nutrient", _TEXT, "Name, such as Iron or Vitamin C"),
                ("unit", _TEXT, "Unit of all amounts: kcal, g, mg or µg"),
                ("nutrient_group", _TEXT, "Main nutrients, Minerals, Vitamins, Kinds of fat or Other"),
                (
                    "daily_value",
                    _NUM,
                    "What an adult needs in a day (Daily Value of the Food and Drug Administration). Empty: "
                    "there is none",
                ),
                ("is_limit", BooleanType(), "The Daily Value is what one should stay under, as for sodium"),
            ],
            1,
            "Nutrients, their units, and how much of each an adult needs in a day",
            rules.NUTRIENT,
        ),
        (
            GROUP,
            [
                ("food_group_id", _INT, "Group of foods"),
                _GROUP,
                ("foods", _INT, "Foods in it"),
            ],
            1,
            "Groups of foods",
            rules.GROUP,
        ),
        (
            FOOD,
            [
                _FOOD_ID,
                _NAME,
                _GROUP_ID,
                _GROUP,
                _SOURCE,
                *(_amount(*item) for item in COLUMNS.items()),
                ("protein_per_100_kcal_g", _NUM, "Protein in as much of the food as has 100 kcal, g"),
                _PORTION,
                _PORTION_G,
                ("portion_kcal", _NUM, "Energy of the usual portion, kcal"),
                ("portion_protein_g", _NUM, "Protein of the usual portion, g"),
                (
                    "rich_in",
                    _TEXT,
                    "Nutrients of which the usual portion has at least 20% of the need of a day, the most first",
                ),
                (
                    "high_in",
                    _TEXT,
                    "Fat, saturated fat, sodium or cholesterol, where the usual portion has at least 20% "
                    "of the limit of a day",
                ),
                ("published_on", DateType(), "Day when the source published it"),
            ],
            1,
            "What is in each food: calories, protein, fat, sugar, fiber, minerals and vitamins in 100 g, the "
            "usual portion, and what it is rich in. One row for each food; the same food can be in several sources",
            rules.FOOD,
        ),
        (
            AMOUNT,
            [
                ("food_id", _LONG, "Food. Joins to fct_food"),
                _NUTRIENT_ID,
                _NAME,
                _GROUP_ID,
                _GROUP,
                _SOURCE,
                ("nutrient", _TEXT, "Name, such as Iron or Vitamin C"),
                ("unit", _TEXT, "Unit of the amounts: kcal, g, mg or µg"),
                ("amount_per_100g", _NUM, "Amount in 100 g of the food"),
                (
                    "day_share_per_100g_pct",
                    _NUM,
                    "Part of the need of a day in 100 g, %. Empty: none is set",
                ),
                _PORTION,
                _PORTION_G,
                ("amount_per_portion", _NUM, "Amount in the usual portion"),
                ("day_share_per_portion_pct", _NUM, "Part of the need of a day in the usual portion, %"),
                ("amount_per_100_kcal", _NUM, "Amount in as much of the food as has 100 kcal"),
            ],
            2,
            "Each nutrient of each food: in 100 g, in the usual portion, and as part of the need of a day. For foods "
            "with the most iron or vitamin C, start here with nutrient = 'Iron'. Dried herbs are first in 100 g, but "
            "nobody eats that much: day_share_per_portion_pct is fairer. For what people eat every day, take "
            "food_source = 'As people eat them'",
            rules.AMOUNT,
        ),
        (
            PORTION,
            [
                ("food_id", _LONG, "Food. Joins to fct_food"),
                _PORTION_NO,
                _NAME,
                _SOURCE,
                ("portion", _TEXT, "Portion, such as 1 cup, 1 slice or usual amount"),
                ("grams", _NUM, "Weight, g"),
                ("energy_kcal", _NUM, "Energy, kcal"),
                ("protein_g", _NUM, "Protein, g"),
            ],
            2,
            "What a cup, a slice, a piece or a spoon of each food weighs, with its calories and protein",
            rules.PORTION,
        ),
        (
            GROUPS,
            [
                _GROUP_ID,
                _GROUP,
                ("foods", _INT, "Foods in it"),
                *(
                    (c, _NUM, f"{COLUMNS[c]} in 100 g of the middle food of the group (median)")
                    for c in (
                        "energy_kcal",
                        "protein_g",
                        "fat_g",
                        "carbohydrate_g",
                        "sugar_g",
                        "fiber_g",
                        "sodium_mg",
                    )
                ),
            ],
            1,
            "Groups of foods compared: calories, protein, sugar, fiber and sodium in 100 g of the middle food",
            rules.GROUPS,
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
    ensure_namespace(ctx.catalog, "brz_foods", {"comment": f"Bronze: foods, as delivered. {CREDIT}"})
    tables = {
        kind: ensure_table(
            ctx.catalog, RAW[kind], schema, properties={"comment": f"Rows of the source, as delivered. {CREDIT}"}
        )
        for kind, schema in RAW_SCHEMAS.items()
    }
    # Foods are written last, so an archive counts as loaded only when all of it is there
    known = {r["file"] for r in ctx.sql(f"SELECT DISTINCT file FROM {_t(RAW['food'])}").to_pylist()}  # noqa: S608
    marks = {"olh.run_id": ctx.run_id}
    total = 0
    with client(transport) as http:
        archives = source.newest(http, get_settings().foods_url, wait_s)
        fresh = [a for a in archives if a.name not in known]
        for archive in fresh:
            parts = source.read(http, archive, wait_s)
            for kind in ("nutrient", "portion", "food"):
                total += parts[kind].num_rows
                tables[kind].overwrite(
                    conform(_stamped(parts[kind], ctx.run_id), tables[kind]),
                    overwrite_filter=In("food_set", {archive.kind}),
                    snapshot_properties=marks,
                )
    ctx.lineage([SOURCE], list(RAW.values()))
    if not fresh:
        return StepOutcome(rows_in=0, rows_out=0, message="The newest foods are here already")
    return StepOutcome(rows_in=total, rows_out=total, message=f"{total:,} rows from {len(fresh)} archives")


def _typed(ctx: StepContext) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    for kind, ident in RAW.items():
        con.register(f"{kind}_raw", ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    ways = [(i, n.ids[0], way) for n in NUTRIENTS for way, i in enumerate(n.ids)]
    con.register("ways", pa.table(dict(zip(("source_id", "nutrient_id", "way"), zip(*ways, strict=True), strict=True))))
    foods, nutrients = zip(*MISTAKES, strict=True)
    con.register("mistakes", pa.table({"food_id": foods, "nutrient_id": nutrients}))
    for name, query in (("food", sql.FOOD_SQL), ("amount", sql.AMOUNT_SQL), ("portion", sql.PORTION_SQL)):
        con.execute(f"CREATE TABLE {name} AS {query}")
    return con


def refine(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "slv_foods", {"comment": f"Silver: foods, typed. {CREDIT}"})
    con = _typed(ctx)
    ((foods, double, unnamed, empty, much),) = con.sql(
        "SELECT count(*), count(*) - count(DISTINCT food_id), count(*) FILTER (coalesce(food, '') = ''), "
        "count(*) FILTER (food_id NOT IN (SELECT food_id FROM amount)), "
        "(SELECT count(*) FROM (SELECT food_id FROM amount WHERE nutrient_id IN (1003, 1004, 1005, 1051) "
        "GROUP BY food_id HAVING sum(amount) > 110)) FROM food"
    ).fetchall()
    ident = SILVER["food"]
    checks = [
        ctx.quality(ident, "each food is there once and has a name", double + unnamed == 0, double + unnamed, 0),
        ctx.quality(ident, "nearly every food has nutrients", empty <= foods / 100, empty, foods // 100),
        ctx.quality(SILVER["amount"], "100 g of a food are not more than 100 g", much == 0, much, 0),
    ]
    if not all(checks):
        raise DataQualityError(
            f"{double} foods are there twice, {unnamed} have no name, {empty} of {foods} have no nutrients, and the "
            f"nutrients of {much} weigh more than the food"
        )
    total = 0
    for kind, name in SILVER.items():
        tbl = ensure_table(
            ctx.catalog, name, SILVER_SCHEMAS[kind], properties={"comment": f"{kind.title()}s of foods. {CREDIT}"}
        )
        rows = con.sql(f"SELECT * FROM {kind} ORDER BY ALL").to_arrow_table()  # noqa: S608
        tbl.overwrite(conform(_stamped(rows, ctx.run_id), tbl), snapshot_properties={"olh.run_id": ctx.run_id})
        total += rows.num_rows
    ctx.lineage(list(RAW.values()), list(SILVER.values()))
    return StepOutcome(rows_in=total, rows_out=total, message=f"{foods:,} foods")


def build_gold(ctx: StepContext) -> StepOutcome:
    ensure_namespace(ctx.catalog, "gld_foods", {"comment": f"Gold: what is in food. {CREDIT}"})
    con = duckdb.connect()
    for kind, ident in SILVER.items():
        con.register(kind, ctx.sql(f"SELECT * EXCLUDE (_batch_id, _ingested_at) FROM {_t(ident)}"))  # noqa: S608
    con.register("sets", pa.table({"food_set": list(SETS), "food_source": [name for name, _ in SETS.values()]}))
    nutrients = pa.Table.from_pylist(
        [
            {
                "nutrient_id": n.ids[0],
                "nutrient": n.name,
                "unit": n.unit,
                "nutrient_group": n.group,
                "daily_value": n.daily,
                "is_limit": n.limit,
            }
            for n in NUTRIENTS
        ]
    )
    con.register("dim_nutrient", nutrients)
    con.execute(f"CREATE TABLE dim_food_group AS {sql.GROUP_SQL}")
    con.execute(f"CREATE TABLE usual AS {sql.USUAL_SQL}")
    con.execute(f"CREATE TABLE fct_food AS {sql.FOOD_GOLD_SQL}")
    queries = {
        NUTRIENT: "SELECT * FROM dim_nutrient",
        GROUP: "SELECT * FROM dim_food_group",
        FOOD: "SELECT * FROM fct_food",
        AMOUNT: sql.AMOUNT_GOLD_SQL,
        PORTION: sql.PORTION_GOLD_SQL,
        GROUPS: sql.GROUP_GOLD_SQL,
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
    return StepOutcome(
        rows_in=n,
        rows_out=n,
        snapshot_id=ctx.catalog.load_table(FOOD).current_snapshot().snapshot_id,
        message=f"{ready[FOOD].num_rows:,} foods, {ready[AMOUNT].num_rows:,} amounts of {len(NUTRIENTS)} nutrients",
    )


pipeline = Pipeline(
    name="foods_medallion",
    title="What is in food: Bronze → Silver → Gold",
    description="Loads FoodData Central of the US Department of Agriculture: what is in 13,600 foods and dishes. "
    "Builds one row for each food with calories, protein, fat, sugar, fiber, minerals and vitamins, what it is rich "
    "in and the usual portion, each nutrient as part of the need of a day, the weight of a cup or a slice, and groups "
    "of foods compared in Gold.",
    domain="foods",
    example="Which foods have the most iron in a portion?",
    refresh=Refresh("35 8 * * 2"),
    joins=(
        Join(AMOUNT, NUTRIENT, "nutrient_id"),
        *(Join(t, GROUP, "food_group_id") for t in (FOOD, AMOUNT, GROUPS)),
        *(Join(t, FOOD, "food_id") for t in (AMOUNT, PORTION)),
    ),
    topics=(
        "food",
        "foods",
        "nutrition",
        "nutrients",
        "nutrient",
        "calories",
        "calorie",
        "kcal",
        "protein",
        "vitamin",
        "vitamins",
        "vitamin c",
        "vitamin d",
        "iron in",
        "most iron",
        "fiber",
        "dietary fiber",
        "sodium",
        "saturated fat",
        "cholesterol",
        "caffeine",
        "carbohydrates",
        "sugar in",
        "healthy food",
        "diet",
        "vegetables",
        "fruit",
        "how much does a cup weigh",
    ),
    steps=[
        Step("ingest", "Download the archives that are new", ingest, [SOURCE], list(RAW.values())),
        Step("refine", "Type and check them", refine, list(RAW.values()), list(SILVER.values())),
        Step("gold", "Foods, nutrients, portions and groups", build_gold, list(SILVER.values()), list(GOLD)),
    ],
)
