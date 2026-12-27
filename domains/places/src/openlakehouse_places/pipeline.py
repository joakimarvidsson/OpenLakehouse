"""County profiles: one row for each US county with figures of eight other pipelines, how it ranks, and which counties
are most like it (ADR-0188). It loads nothing itself: it reads Gold tables that are there, and says which are missing.

Tables (all Iceberg, catalog-managed by Polaris):

* ``gld_places.dim_figure``           what each figure is, its unit, and the pipeline that it comes from
* ``gld_places.dim_county``           the counties with a profile and where they are
* ``gld_places.fct_county_profile``   one row for each county, a column for each figure
* ``gld_places.fct_county_figure``    one row for each county and figure: value, year, rank, and five years before
* ``gld_places.fct_similar_county``   the ten counties most like each county
"""

from __future__ import annotations

from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import Join, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.quality import pa as pandera
from openlakehouse.quality import validate
from pyiceberg.schema import Schema
from pyiceberg.types import DoubleType, IntegerType, LongType, NestedField, StringType

from .figures import AREAS_SQL, FIGURES, NEEDED, PLACES, RANKED_SQL, Figure

FIGURE, COUNTY = "gld_places.dim_figure", "gld_places.dim_county"
PROFILE, COUNTY_FIGURE = "gld_places.fct_county_profile", "gld_places.fct_county_figure"
SIMILAR = "gld_places.fct_similar_county"
CREDIT = "Sources: see dim_figure"
NEIGHBOURS = 10  # similar counties for each county
IN_COMMON = 6  # Two counties are compared only with this many figures that both have.

Column = tuple[str, Any, str]
_TEXT, _INT, _LONG, _NUM = StringType(), IntegerType(), LongType(), DoubleType()


def _schema(columns: list[Column], key: int) -> Schema:
    """The first ``key`` columns are required and identify a row."""
    return Schema(
        *[NestedField(i, name, kind, required=i <= key, doc=doc) for i, (name, kind, doc) in enumerate(columns, 1)],
        identifier_field_ids=list(range(1, key + 1)),
    )


_CODE: Column = ("county_code", _TEXT, "Number of the county of five digits (FIPS). Joins to dim_county")
_PLACE: Column = ("place", _TEXT, "Name with its state, such as Harris, Texas")
_STATE: Column = ("state_code", _TEXT, "State such as TX. Joins to dim_state")
_KEY = pandera.Column(str, pandera.Check.str_matches(r"^[0-9]{5}$"), nullable=False)
_ONCE = pandera.Column(str, pandera.Check.str_matches(r"^[0-9]{5}$"), nullable=False, unique=True)
_SHARE = pandera.Column(None, pandera.Check.in_range(0, 100), nullable=False)

GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            FIGURE,
            [
                ("figure", _TEXT, "Name of the figure, and of its column in fct_county_profile"),
                ("title", _TEXT, "What it says"),
                ("topic", _TEXT, "people, money, health or safety"),
                ("unit", _TEXT, "Unit of value"),
                ("better", _TEXT, "high or low, where most people would agree. Else empty"),
                ("source_table", _TEXT, "Table that it is worked out from"),
                ("pipeline", _TEXT, "Pipeline that loads this table"),
                ("year", _INT, "Year of the values"),
                ("counties", _INT, "Counties with a value"),
                ("median", _NUM, "Value of the county in the middle"),
            ],
            1,
            "The figures of the county profiles, with the median county",
            pandera.DataFrameSchema(
                {
                    "figure": pandera.Column(str, nullable=False, unique=True),
                    "counties": pandera.Column(None, pandera.Check.gt(0), nullable=False),
                }
            ),
        ),
        (
            COUNTY,
            [
                _CODE,
                _PLACE,
                ("county", _TEXT, "Name alone. Many states have a county of the same name"),
                _STATE,
                ("region", _TEXT, "Northeast, Midwest, South or West"),
                ("latitude", _NUM, "Latitude of its middle. Empty: not known"),
                ("longitude", _NUM, "Longitude of its middle. Empty: not known"),
            ],
            1,
            "US counties with a profile. Small counties of Virginia and Hawaii whose income is told together are one",
            pandera.DataFrameSchema({"county_code": _ONCE, "state_code": pandera.Column(str, nullable=False)}),
        ),
        (
            PROFILE,
            [_CODE, _PLACE, _STATE, *((f.figure, _NUM, f"{f.title} ({f.unit})") for f in FIGURES)],
            1,
            "Everything about a US county in one row: people, income, output, house prices, moves, air, road deaths, "
            "storm damage and health care. To compare counties or find those with several properties. Each figure is "
            "of its newest year, see dim_figure. Empty: not known",
            pandera.DataFrameSchema(
                {
                    "county_code": _ONCE,
                    "population": pandera.Column(None, pandera.Check.gt(0), nullable=True),
                }
            ),
        ),
        (
            COUNTY_FIGURE,
            [
                _CODE,
                ("figure", _TEXT, "Which figure. Joins to dim_figure"),
                _PLACE,
                ("year", _INT, "Year of the value"),
                ("value", _NUM, "Value, in the unit of dim_figure"),
                ("value_5y_before", _NUM, "Value five years before, where the source has one"),
                ("rank_in_usa", _INT, "1 is the county with the highest value"),
                ("counties", _INT, "Counties with a value"),
                ("percentile", _NUM, "Share of counties with a lower value, %. 50 is the middle"),
            ],
            2,
            "How each US county ranks among all counties, one row for each figure. For what is special about a county",
            pandera.DataFrameSchema(
                {"county_code": _KEY, "percentile": _SHARE, "value": pandera.Column(None, nullable=False)},
                unique=["county_code", "figure"],
            ),
        ),
        (
            SIMILAR,
            [
                _CODE,
                ("place_in_list", _INT, "1 is the most similar"),
                _PLACE,
                ("similar_place", _TEXT, "Name of the similar county with its state"),
                ("similar_county", _TEXT, "Number of the similar county. Joins to dim_county on county_code"),
                (
                    "difference",
                    _NUM,
                    "Mean difference of their percentiles, 0 is the same. Small counties are more often alike",
                ),
                ("figures", _INT, "Figures that both have"),
            ],
            2,
            f"The {NEIGHBOURS} US counties most like each county, by how they rank in all figures of the profile that "
            f"both have, at least {IN_COMMON}",
            pandera.DataFrameSchema(
                {"county_code": _KEY, "similar_county": _KEY, "difference": _SHARE},
                checks=pandera.Check(
                    lambda t: t["county_code"] != t["similar_county"], error="a county is not its own neighbour"
                ),
                unique=["county_code", "similar_county"],
            ),
        ),
    )
}


def similar(codes: list[str], ranks: np.ndarray) -> pa.Table:
    """The nearest counties by percentile. ``ranks`` has a row for each county and a column for each figure, with NaN
    where a figure is not known: only what both have counts, as the root of the mean square."""
    known = ~np.isnan(ranks)
    values = np.where(known, ranks, 0.0)
    out: dict[str, list[Any]] = {
        k: [] for k in ("county_code", "place_in_list", "similar_county", "difference", "figures")
    }
    for i, code in enumerate(codes):
        both = known & known[i]
        count = both.sum(axis=1)
        squares = (((values - values[i]) ** 2) * both).sum(axis=1)
        far = np.where(count >= IN_COMMON, np.sqrt(squares / np.maximum(count, 1)), np.inf)
        far[i] = np.inf
        # Sorted by difference, then by code, so that a second run gives the same.
        nearest = np.lexsort((np.arange(len(codes)), far))[:NEIGHBOURS]
        for place, j in enumerate((j for j in nearest if np.isfinite(far[j])), 1):
            for name, value in zip(out, (code, place, codes[j], round(float(far[j]), 2), int(count[j])), strict=True):
                out[name].append(value)
    return pa.table(out)


def _there(ctx: StepContext) -> list[Figure]:
    if not ctx.catalog.table_exists(NEEDED):
        raise ValueError("Run the pipeline us_counties_medallion first: a profile needs the list of counties")
    return [f for f in FIGURES if ctx.catalog.table_exists(f.table)]


def build(ctx: StepContext) -> StepOutcome:
    """Work out every figure whose table is there, then the profiles, the ranks and the similar counties."""
    figures = _there(ctx)
    missing = sorted({f.pipeline for f in FIGURES} - {f.pipeline for f in figures})
    if missing:
        ctx.log(f"Not in the profiles, because these pipelines have not run: {', '.join(missing)}", "WARNING")
    con = duckdb.connect()
    con.register("counties", ctx.sql(f"SELECT * FROM lakehouse.{NEEDED}"))  # noqa: S608
    con.execute(f"CREATE TABLE areas AS {AREAS_SQL}")
    if ctx.catalog.table_exists(PLACES):
        con.register("places", ctx.sql(f"SELECT place_code, latitude, longitude FROM lakehouse.{PLACES}"))  # noqa: S608
    else:
        con.execute("CREATE TABLE places (place_code VARCHAR, latitude DOUBLE, longitude DOUBLE)")
    con.execute(
        "CREATE TABLE ranked (county_code VARCHAR, figure VARCHAR, year INT, value DOUBLE, value_5y_before DOUBLE, "
        "rank_in_usa INT, counties INT, percentile DOUBLE)"
    )
    for table in dict.fromkeys(f.table for f in figures):
        con.register("source", ctx.sql(f"SELECT * FROM lakehouse.{table}"))  # noqa: S608
        for f in (f for f in figures if f.table == table):
            con.execute(f"INSERT INTO ranked {RANKED_SQL.format(figure=f.figure, query=f.query)}")
    con.register(
        "about",
        pa.table(
            {k: [getattr(f, k) for f in FIGURES] for k in ("figure", "title", "topic", "unit", "better")}
            | {"source_table": [f.table for f in FIGURES], "pipeline": [f.pipeline for f in FIGURES]}
        ),
    )
    names = "SELECT DISTINCT area_code AS county_code, place, state_code FROM areas"
    pivot = ", ".join(f"max(value) FILTER (figure = '{f.figure}') AS {f.figure}" for f in FIGURES)
    queries = {
        FIGURE: "SELECT a.* REPLACE (nullif(better, '') AS better), max(r.year) AS year, max(r.counties) AS counties, "
        "median(r.value) AS median FROM about a JOIN ranked r USING (figure) GROUP BY ALL ORDER BY figure",
        COUNTY: "SELECT DISTINCT ON (a.area_code) a.area_code AS county_code, a.place, a.county_name AS county, "
        "a.state_code, a.region, p.latitude, p.longitude FROM areas a LEFT JOIN places p ON p.place_code = a.area_code "
        "WHERE a.area_code IN (SELECT county_code FROM ranked) ORDER BY 1",
        PROFILE: f"SELECT county_code, any_value(place) AS place, any_value(state_code) AS state_code, {pivot} "  # noqa: S608
        f"FROM ranked JOIN ({names}) USING (county_code) GROUP BY 1 ORDER BY 1",
        COUNTY_FIGURE: f"SELECT * EXCLUDE (state_code) FROM ranked JOIN ({names}) USING (county_code) "  # noqa: S608
        "ORDER BY county_code, figure",
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    columns = [f.figure for f in figures]
    ranks = ", ".join(f"max(percentile) FILTER (figure = '{n}') AS {n}" for n in columns)
    wide = con.sql(f"SELECT county_code, {ranks} FROM ranked GROUP BY 1 ORDER BY 1").to_arrow_table()  # noqa: S608
    matrix = np.column_stack([wide[n].to_numpy().astype(float) for n in columns])
    con.register("alike", similar(wide["county_code"].to_pylist(), matrix))
    ready[SIMILAR] = con.sql(
        f"WITH names AS ({names}) SELECT s.*, a.place, b.place AS similar_place FROM alike s "  # noqa: S608
        "JOIN names a USING (county_code) JOIN names b ON b.county_code = s.similar_county ORDER BY 1, 2"
    ).to_arrow_table()
    ensure_namespace(ctx.catalog, "gld_places", {"comment": f"Gold: profiles of US counties. {CREDIT}"})
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage([NEEDED, *dict.fromkeys(f.table for f in figures)], list(GOLD))
    counties = ready[PROFILE].num_rows
    return StepOutcome(
        rows_in=ready[COUNTY_FIGURE].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(PROFILE).current_snapshot().snapshot_id,
        message=f"{counties} counties with {len(columns)} figures"
        + (f", without {', '.join(missing)}" if missing else ""),
    )


pipeline = Pipeline(
    name="county_profiles",
    title="US county profiles: Gold → Gold",
    description="Puts what the other pipelines know about each US county in one row: people, income, output, house "
    "prices, moves, air, road deaths, storm damage and health care. Says how each county ranks, and which counties are "
    "most like it. Loads nothing itself: run us_counties_medallion first, and those of moves, air, roads, hazards and "
    "Medicare for all figures.",
    domain="places",
    example="Which counties are most like Travis, Texas?",
    refresh=Refresh("0 8 * * 5"),
    joins=(
        Join(PROFILE, COUNTY, "county_code"),
        Join(COUNTY_FIGURE, COUNTY, "county_code"),
        Join(COUNTY_FIGURE, FIGURE, "figure"),
        Join(SIMILAR, COUNTY, "county_code"),
        Join(SIMILAR, COUNTY, "similar_county", "county_code"),
        Join(PROFILE, "gld_us_counties.dim_county", "county_code"),
    ),
    topics=(
        "similar counties",
        "counties like",
        "counties are like",
        "counties are most like",
        "like the county",
        "profile of a county",
        "county profile",
        "compare counties",
        "compare the counties",
        "best counties to live",
        "place to live",
        "places to live",
        "where to live",
    ),
    params=[],
    steps=[Step("build", "Work out figures, ranks and similar counties", build, [NEEDED], list(GOLD))],
)
