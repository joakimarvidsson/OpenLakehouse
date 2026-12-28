"""State profiles: one row for each US state with figures of ten other pipelines, how it ranks, and which states are
most like it (ADR-0235). It loads nothing itself: it reads Gold tables that are there, and says which are missing.

Tables (all Iceberg, catalog-managed by Polaris):

* ``gld_state_profiles.dim_figure``         what each figure is, its unit, and the pipeline that it comes from
* ``gld_state_profiles.dim_state``          the 50 states and the District of Columbia with region and division
* ``gld_state_profiles.fct_state_profile``  one row for each state, a column for each figure
* ``gld_state_profiles.fct_state_figure``   one row for each state and figure: value, year, rank, five years before
* ``gld_state_profiles.fct_similar_state``  the five states most like each state
"""

from __future__ import annotations

from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import Join, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.pipelines.profiles import place_columns, places_sql, similar
from openlakehouse.pipelines.us_states import STATES
from openlakehouse.quality import pa as pandera
from openlakehouse.quality import validate
from pyiceberg.schema import Schema

from .pipeline import _INT, _NUM, _SHARE, _TEXT, CREDIT, Column, _schema
from .state_figures import FIGURES, NEEDED, RANKED_SQL, TABLES, Figure

NAMESPACE = "gld_state_profiles"
FIGURE, STATE = f"{NAMESPACE}.dim_figure", f"{NAMESPACE}.dim_state"
PROFILE, RANK = f"{NAMESPACE}.fct_state_profile", f"{NAMESPACE}.fct_state_figure"
SIMILAR = f"{NAMESPACE}.fct_similar_state"
NEIGHBOURS = 5  # similar states for each state
IN_COMMON, SHARE = 6, 0.75  # Compared only with this many figures that both have, and this part of its own.

_CODE: Column = ("state_code", _TEXT, "State such as TX, or DC. Joins to dim_state")
_NAME: Column = ("state", _TEXT, "Name of the state")
_KEY = pandera.Column(str, pandera.Check.isin(sorted(STATES)), nullable=False)
_ONCE = pandera.Column(str, pandera.Check.isin(sorted(STATES)), nullable=False, unique=True)
_NAMED = pandera.Column(str, nullable=False)

GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            FIGURE,
            [
                ("figure", _TEXT, "Name of the figure, and of its column in fct_state_profile"),
                ("title", _TEXT, "What it says"),
                ("topic", _TEXT, "people, money, work, homes, health, safety or climate"),
                ("unit", _TEXT, "Unit of value"),
                ("better", _TEXT, "high or low, where most people would agree. Else empty"),
                ("source_table", _TEXT, "Table that it is worked out from"),
                ("pipeline", _TEXT, "Pipeline that loads this table"),
                ("year", _INT, "Year of the values"),
                ("states", _INT, "States with a value"),
                ("median", _NUM, "Value of the state in the middle"),
            ],
            1,
            "The figures of the US state profiles, with the state in the middle",
            pandera.DataFrameSchema(
                {
                    "figure": pandera.Column(str, nullable=False, unique=True),
                    "states": pandera.Column(None, pandera.Check.in_range(1, len(STATES)), nullable=False),
                }
            ),
        ),
        (
            STATE,
            [
                _CODE,
                _NAME,
                ("region", _TEXT, "Northeast, Midwest, South or West"),
                ("division", _TEXT, "One of the nine divisions of the Census Bureau, such as Pacific"),
            ],
            1,
            "The 50 US states and the District of Columbia",
            pandera.DataFrameSchema({"state_code": _ONCE, "state": _NAMED}),
        ),
        (
            PROFILE,
            [
                _CODE,
                _NAME,
                ("region", _TEXT, "Northeast, Midwest, South or West"),
                *((f.figure, _NUM, f"{f.title} ({f.unit})") for f in FIGURES),
            ],
            1,
            "Everything about a US state in one row: people, incomes, poverty, jobs, commutes, rent, home values, new "
            "homes, moves, health, overdoses, homicides, air, road deaths, storm damage and climate. To compare states "
            "or find those with several properties. Each figure is of its newest year, see dim_figure. Empty: not "
            "known",
            pandera.DataFrameSchema(
                {
                    "state_code": _ONCE,
                    "state": _NAMED,
                    "population": pandera.Column(None, pandera.Check.gt(0), nullable=False),
                }
            ),
        ),
        (
            RANK,
            [
                _CODE,
                ("figure", _TEXT, "Which figure. Joins to dim_figure"),
                _NAME,
                ("title", _TEXT, "What the figure says"),
                ("unit", _TEXT, "Unit of value"),
                ("year", _INT, "Year of the value"),
                ("value", _NUM, "Value, in this unit"),
                ("value_5y_before", _NUM, "Value five years before, where the source has one"),
                *place_columns("state", _TEXT, _INT),
                ("states", _INT, "States with a value"),
                ("percentile", _NUM, "Share of states with a lower value, %. 50 is the middle"),
            ],
            2,
            "How each US state ranks among all states, one row for each figure. What a state is best at: best_rank, "
            "what it is worst at: worst_rank, what is special about it: standing",
            pandera.DataFrameSchema(
                {"state_code": _KEY, "percentile": _SHARE, "value": pandera.Column(None, nullable=False)},
                unique=["state_code", "figure"],
            ),
        ),
        (
            SIMILAR,
            [
                _CODE,
                ("place_in_list", _INT, "1 is the most similar"),
                _NAME,
                ("similar_name", _TEXT, "Name of the similar state"),
                ("similar_state", _TEXT, "Code of the similar state. Joins to dim_state on state_code"),
                ("difference", _NUM, "Mean difference of their percentiles, 0 is the same"),
                ("figures", _INT, "Figures that both have"),
            ],
            2,
            f"The {NEIGHBOURS} US states most like each state, by how they rank in all figures that both have",
            pandera.DataFrameSchema(
                {"state_code": _KEY, "similar_state": _KEY, "difference": _SHARE},
                checks=pandera.Check(
                    lambda t: t["state_code"] != t["similar_state"], error="a state is not its own neighbour"
                ),
                unique=["state_code", "similar_state"],
            ),
        ),
    )
}


def _tables(f: Figure) -> list[str]:
    return [TABLES[name] for name in f.tables]


def build(ctx: StepContext) -> StepOutcome:
    """Work out every figure whose tables are there, then the profiles, the ranks and the similar states."""
    if not ctx.catalog.table_exists(NEEDED):
        raise ValueError("Run the pipeline us_counties_medallion first: a profile needs the people of each state")
    figures = [f for f in FIGURES if all(ctx.catalog.table_exists(t) for t in _tables(f))]
    missing = sorted({f.pipeline for f in FIGURES} - {f.pipeline for f in figures})
    if missing:
        ctx.log(f"Not in the profiles, because these pipelines have not run: {', '.join(missing)}", "WARNING")
    con = duckdb.connect()
    states = [{"state_code": code, "state": s, "region": r, "division": d} for code, (s, r, d) in STATES.items()]
    con.register("states", pa.Table.from_pylist(states))
    for name in dict.fromkeys(t for f in figures for t in f.tables):
        con.register(name, ctx.sql(f"SELECT * FROM lakehouse.{TABLES[name]}"))  # noqa: S608
    for i, f in enumerate(figures):
        start = "CREATE TABLE ranked AS" if i == 0 else "INSERT INTO ranked"
        con.execute(f"{start} {RANKED_SQL.format(figure=f.figure, query=f.query)}")
    con.register(
        "about",
        pa.table(
            {k: [getattr(f, k) for f in FIGURES] for k in ("figure", "title", "topic", "unit", "better", "pipeline")}
            | {"source_table": [_tables(f)[0] for f in FIGURES]}
        ),
    )
    pivot = ", ".join(f"max(value) FILTER (figure = '{f.figure}') AS {f.figure}" for f in FIGURES)
    queries = {
        FIGURE: "SELECT a.* REPLACE (nullif(better, '') AS better), max(r.year) AS year, max(r.states) AS states, "
        "median(r.value) AS median FROM about a JOIN ranked r USING (figure) GROUP BY ALL ORDER BY figure",
        STATE: "SELECT * FROM states ORDER BY 1",
        PROFILE: "SELECT s.* EXCLUDE (division), p.* EXCLUDE (state_code) FROM states s "  # noqa: S608
        f"JOIN (SELECT state_code, {pivot} FROM ranked GROUP BY 1) p USING (state_code) ORDER BY 1",
        RANK: f"SELECT r.*, s.state, a.title, a.unit, {places_sql('states')} FROM ranked r "  # noqa: S608
        "JOIN states s USING (state_code) JOIN about a USING (figure) ORDER BY state_code, figure",
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    columns = [f.figure for f in figures]
    ranks = ", ".join(f"max(percentile) FILTER (figure = '{n}') AS {n}" for n in columns)
    wide = con.sql(f"SELECT state_code, {ranks} FROM ranked GROUP BY 1 ORDER BY 1").to_arrow_table()  # noqa: S608
    alike = similar(
        wide["state_code"].to_pylist(),
        np.column_stack([wide[n].to_numpy().astype(float) for n in columns]),
        key="state_code",
        other="similar_state",
        neighbours=NEIGHBOURS,
        in_common=IN_COMMON,
        share=SHARE,
    )
    con.register("alike", alike)
    ready[SIMILAR] = con.sql(
        "SELECT n.*, a.state, b.state AS similar_name FROM alike n JOIN states a USING (state_code) "
        "JOIN states b ON b.state_code = n.similar_state ORDER BY 1, 2"
    ).to_arrow_table()
    ensure_namespace(ctx.catalog, NAMESPACE, {"comment": f"Gold: profiles of US states. {CREDIT}"})
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(dict.fromkeys([NEEDED, *(t for f in figures for t in _tables(f))])), list(GOLD))
    return StepOutcome(
        rows_in=ready[RANK].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(PROFILE).current_snapshot().snapshot_id,
        message=f"{ready[PROFILE].num_rows} states with {len(columns)} figures"
        + (f", without {', '.join(missing)}" if missing else ""),
    )


pipeline = Pipeline(
    name="state_profiles",
    title="US state profiles: Gold → Gold",
    description="Puts what the other pipelines know about each US state in one row: people, incomes, poverty, jobs, "
    "commutes, rent, new homes, moves, health, overdoses, homicides, air, road deaths, storm damage and climate. Says "
    "how each state ranks, and which states are most like it. Loads nothing itself: run us_counties_medallion first, "
    "and those of households, businesses, homes, moves, air, roads, hazards, Medicare, health and climate for all "
    "figures.",
    domain="places",
    example="Which states are most like Oregon?",
    refresh=Refresh("30 11 * * 5"),
    joins=(
        Join(PROFILE, STATE, "state_code"),
        Join(RANK, STATE, "state_code"),
        Join(RANK, FIGURE, "figure"),
        Join(SIMILAR, STATE, "state_code"),
        Join(SIMILAR, STATE, "similar_state", "state_code"),
        Join(STATE, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "similar states",
        "states like",
        "states are like",
        "states are most like",
        "state is most like",
        "like the state",
        "state profile",
        "profile of a state",
        "profile of the state",
        "compare states",
        "compare the states",
        "best states to live",
        "best state to live",
        "special about the state",
    ),
    params=[],
    steps=[Step("build", "Work out figures, ranks and similar states", build, [NEEDED], list(GOLD))],
)
