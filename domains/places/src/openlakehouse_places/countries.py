"""Country profiles: one row for each country of the world with figures of seven other pipelines, how it ranks, and
which countries are most like it (ADR-0203). It loads nothing itself: it reads Gold tables that are there, and says
which are missing.

Tables (all Iceberg, catalog-managed by Polaris). ``gld_countries.dim_country`` is the dimension of all:

* ``gld_country_profiles.dim_figure``           what each figure is, its unit, and the pipeline that it comes from
* ``gld_country_profiles.fct_country_profile``  one row for each country, a column for each figure
* ``gld_country_profiles.fct_country_figure``   one row for each country and figure: value, year, rank, 5 years before
* ``gld_country_profiles.fct_similar_country``  the ten countries most like each country
"""

from __future__ import annotations

from typing import Any

import duckdb
import numpy as np
import pyarrow as pa
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import Join, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.pipelines.profiles import place_columns, places_sql, similar
from openlakehouse.quality import pa as pandera
from openlakehouse.quality import validate
from pyiceberg.schema import Schema

from .country_figures import COUNTRIES, FIGURES, NEEDED, OLDEST, RANKED_SQL, TABLES, Figure
from .pipeline import _INT, _NUM, _SHARE, _TEXT, CREDIT, Column, _schema

NAMESPACE = "gld_country_profiles"
FIGURE, PROFILE = f"{NAMESPACE}.dim_figure", f"{NAMESPACE}.fct_country_profile"
RANK, SIMILAR = f"{NAMESPACE}.fct_country_figure", f"{NAMESPACE}.fct_similar_country"
NEIGHBOURS = 10  # similar countries for each country
IN_COMMON, SHARE = 10, 0.75  # Compared only with this many figures that both have, and this part of its own.

_CODE: Column = ("country_code", _TEXT, "Country such as DEU (ISO). Joins to gld_countries.dim_country")
_NAME: Column = ("country_name", _TEXT, "Name of the country")
_KEY = pandera.Column(str, pandera.Check.str_matches(r"^[A-Z]{3}$"), nullable=False)
_ONCE = pandera.Column(str, pandera.Check.str_matches(r"^[A-Z]{3}$"), nullable=False, unique=True)

GOLD: dict[str, tuple[Schema, str, Any]] = {
    ident: (_schema(columns, key), f"{comment}. {CREDIT}", contract)
    for ident, columns, key, comment, contract in (
        (
            FIGURE,
            [
                ("figure", _TEXT, "Name of the figure, and of its column in fct_country_profile"),
                ("title", _TEXT, "What it says"),
                ("topic", _TEXT, "people, economy, spending, debt, energy, nature, technology, safety or sport"),
                ("unit", _TEXT, "Unit of value"),
                ("better", _TEXT, "high or low, where most people would agree. Else empty"),
                ("source_table", _TEXT, "Table that it is worked out from"),
                ("pipeline", _TEXT, "Pipeline that loads this table"),
                ("first_year", _INT, "Year of the oldest value that counts"),
                ("last_year", _INT, "Year of the newest value"),
                ("countries", _INT, "Countries with a value"),
                ("median", _NUM, "Value of the country in the middle"),
            ],
            1,
            "The figures of the country profiles, with the country in the middle",
            pandera.DataFrameSchema(
                {
                    "figure": pandera.Column(str, nullable=False, unique=True),
                    "countries": pandera.Column(None, pandera.Check.gt(0), nullable=False),
                }
            ),
        ),
        (
            PROFILE,
            [
                _CODE,
                _NAME,
                ("region", _TEXT, "Part of the world"),
                ("income_group", _TEXT, "Low, lower middle, upper middle or high income, by the World Bank"),
                *((f.figure, _NUM, f"{f.title} ({f.unit})") for f in FIGURES),
            ],
            1,
            "Everything about a country in one row: people, economy, spending, debts, interest rates, electricity, CO2 "
            "and AI models. To compare countries or find those with several properties. Each figure is the newest of "
            f"the country, at most {OLDEST} years behind the others, see fct_country_figure. Empty: not known",
            pandera.DataFrameSchema(
                {
                    "country_code": _ONCE,
                    "population": pandera.Column(None, pandera.Check.gt(0), nullable=True),
                    "clean_pct": pandera.Column(None, pandera.Check.in_range(0, 100.5), nullable=True),
                }
            ),
        ),
        (
            RANK,
            [
                _CODE,
                ("figure", _TEXT, "Which figure. Joins to dim_figure"),
                _NAME,
                ("year", _INT, "Year of the value"),
                ("value", _NUM, "Value, in the unit of dim_figure"),
                ("value_5y_before", _NUM, "Value five years before, where the source has one"),
                ("title", _TEXT, "What the figure says"),
                ("unit", _TEXT, "Unit of value"),
                *place_columns("country", _TEXT, _INT),
                ("rank_in_world", _INT, "1 is the country with the highest value, also where low is better"),
                ("countries", _INT, "Countries with a value"),
                ("percentile", _NUM, "Share of countries with a lower value, %. 50 is the middle"),
            ],
            2,
            "How each country ranks among all countries, one row for each figure. What a country is best "
            "at: best_rank, what it is worst at: worst_rank, what is special about it: standing",
            pandera.DataFrameSchema(
                {"country_code": _KEY, "percentile": _SHARE, "value": pandera.Column(None, nullable=False)},
                unique=["country_code", "figure"],
            ),
        ),
        (
            SIMILAR,
            [
                _CODE,
                ("place_in_list", _INT, "1 is the most similar"),
                _NAME,
                ("similar_name", _TEXT, "Name of the similar country"),
                (
                    "similar_country",
                    _TEXT,
                    "Code of the similar country. Joins to gld_countries.dim_country on country_code",
                ),
                ("difference", _NUM, "Mean difference of their percentiles, 0 is the same"),
                ("figures", _INT, "Figures that both have"),
            ],
            2,
            f"The {NEIGHBOURS} countries most like each country, by how they rank in all figures of the profile that "
            f"both have, at least {IN_COMMON}",
            pandera.DataFrameSchema(
                {"country_code": _KEY, "similar_country": _KEY, "difference": _SHARE},
                checks=pandera.Check(
                    lambda t: t["country_code"] != t["similar_country"], error="a country is not its own neighbour"
                ),
                unique=["country_code", "similar_country"],
            ),
        ),
    )
}


def _tables(figure: Figure) -> list[str]:
    return [TABLES[t] for t in figure.tables]


def build(ctx: StepContext) -> StepOutcome:
    """Work out every figure whose tables are there, then the profiles, the ranks and the similar countries."""
    if not ctx.catalog.table_exists(NEEDED):
        raise ValueError("Run the pipeline countries_medallion first: a profile needs the list of countries")
    figures = [f for f in FIGURES if all(ctx.catalog.table_exists(t) for t in _tables(f))]
    missing = sorted({f.pipeline for f in FIGURES} - {f.pipeline for f in figures})
    if missing:
        ctx.log(f"Not in the profiles, because these pipelines have not run: {', '.join(missing)}", "WARNING")
    con = duckdb.connect()
    con.register("countries", ctx.sql(f"SELECT * FROM lakehouse.{COUNTRIES} WHERE NOT is_group"))  # noqa: S608
    for name in dict.fromkeys(t for f in figures for t in f.tables):
        con.register(name, ctx.sql(f"SELECT * FROM lakehouse.{TABLES[name]}"))  # noqa: S608
    for i, f in enumerate(figures):
        start = "CREATE TABLE ranked AS" if i == 0 else "INSERT INTO ranked"
        con.execute(f"{start} {RANKED_SQL.format(figure=f.figure, query=f.query, oldest=OLDEST)}")
    con.register(
        "about",
        pa.table(
            {k: [getattr(f, k) for f in FIGURES] for k in ("figure", "title", "topic", "unit", "better", "pipeline")}
            | {"source_table": [_tables(f)[0] for f in FIGURES]}
        ),
    )
    names = "SELECT country_code, country_name FROM countries"
    pivot = ", ".join(f"max(value) FILTER (figure = '{f.figure}') AS {f.figure}" for f in FIGURES)
    queries = {
        FIGURE: "SELECT a.* REPLACE (nullif(better, '') AS better), min(r.year) AS first_year, "
        "max(r.year) AS last_year, max(r.countries) AS countries, median(r.value) AS median "
        "FROM about a JOIN ranked r USING (figure) GROUP BY ALL ORDER BY figure",
        PROFILE: "SELECT country_code, country_name, region, income_group, p.* EXCLUDE (country_code) "  # noqa: S608
        f"FROM countries JOIN (SELECT country_code, {pivot} FROM ranked GROUP BY 1) p USING (country_code) ORDER BY 1",
        RANK: f"SELECT r.*, n.country_name, a.title, a.unit, {places_sql('countries')} "  # noqa: S608
        f"FROM ranked r JOIN ({names}) n USING (country_code) JOIN about a USING (figure) "
        "ORDER BY country_code, figure",
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    columns = [f.figure for f in figures]
    ranks = ", ".join(f"max(percentile) FILTER (figure = '{n}') AS {n}" for n in columns)
    wide = con.sql(f"SELECT country_code, {ranks} FROM ranked GROUP BY 1 ORDER BY 1").to_arrow_table()  # noqa: S608
    alike = similar(
        wide["country_code"].to_pylist(),
        np.column_stack([wide[n].to_numpy().astype(float) for n in columns]),
        key="country_code",
        other="similar_country",
        neighbours=NEIGHBOURS,
        in_common=IN_COMMON,
        share=SHARE,
    )
    con.register("alike", alike)
    ready[SIMILAR] = con.sql(
        f"WITH names AS ({names}) SELECT s.*, a.country_name, b.country_name AS similar_name FROM alike s "  # noqa: S608
        "JOIN names a USING (country_code) JOIN names b ON b.country_code = s.similar_country ORDER BY 1, 2"
    ).to_arrow_table()
    ensure_namespace(ctx.catalog, NAMESPACE, {"comment": f"Gold: profiles of the countries of the world. {CREDIT}"})
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(dict.fromkeys([COUNTRIES, *(t for f in figures for t in _tables(f))])), list(GOLD))
    return StepOutcome(
        rows_in=ready[RANK].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(PROFILE).current_snapshot().snapshot_id,
        message=f"{ready[PROFILE].num_rows} countries with {len(columns)} figures"
        + (f", without {', '.join(missing)}" if missing else ""),
    )


pipeline = Pipeline(
    name="country_profiles",
    title="Country profiles: Gold → Gold",
    description="Puts what the other pipelines know about each country of the world in one row: people, economy, "
    "spending, debts, interest rates, electricity, CO2, AI models, war, refugees, football, ages, the number of people "
    "in 2050, satellites and rockets. Says how each country "
    "ranks, and which countries are most like it. Loads nothing itself: run countries_medallion first, and those of "
    "electricity, emissions, credit, central banks, foreign holdings, AI models, conflicts, refugees, football, "
    "population and space for all figures.",
    domain="places",
    example="Which countries are most like Portugal?",
    refresh=Refresh("0 11 * * 5"),
    joins=(
        Join(PROFILE, COUNTRIES, "country_code"),
        Join(RANK, COUNTRIES, "country_code"),
        Join(RANK, FIGURE, "figure"),
        Join(SIMILAR, COUNTRIES, "country_code"),
        Join(SIMILAR, COUNTRIES, "similar_country", "country_code"),
    ),
    topics=(
        "similar country",
        "similar countries",
        "countries like",
        "countries are like",
        "countries are most like",
        "country is most like",
        "like the country",
        "country profile",
        "profile of a country",
        "profile of the country",
        "compare countries",
        "compare the countries",
        "best countries to live",
        "special about the country",
    ),
    params=[],
    steps=[Step("build", "Work out figures, ranks and similar countries", build, [NEEDED, COUNTRIES], list(GOLD))],
)
