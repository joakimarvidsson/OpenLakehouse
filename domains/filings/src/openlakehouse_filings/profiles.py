"""Company profiles: one row for each company that files with the SEC, with figures of four pipelines, how it ranks
among all companies and in its industry, and which companies are most like it (ADR-0198). It loads nothing itself: it
reads Gold tables that are there, and says which are missing.

Tables (all Iceberg, catalog-managed by Polaris). ``gld_filings.dim_company`` is the dimension of all:

* ``gld_companies.dim_figure``           what each figure is, its unit, and the pipeline that it comes from
* ``gld_companies.fct_company_profile``  one row for each company, a column for each figure
* ``gld_companies.fct_company_figure``   one row for each company and figure: value, year, ranks, and a year before
* ``gld_companies.fct_similar_company``  the ten companies most like each company
"""

from __future__ import annotations

import duckdb
import numpy as np
import pyarrow as pa
from openlakehouse.lakehouse.tables import conform, ensure_namespace, ensure_table
from openlakehouse.pipelines.base import Join, Pipeline, Refresh, Step, StepContext, StepOutcome
from openlakehouse.pipelines.profiles import place_columns, places_sql, similar
from openlakehouse.quality import validate
from pyiceberg.types import DoubleType, IntegerType, StringType

from .pipeline import Column, _schema
from .profile_figures import COMPANIES, FIGURES, LEAST, NEEDED, RANKED_SQL, TABLES, Figure
from .rules import PROFILE_CONTRACT, PROFILE_FIGURE_CONTRACT, RANK_CONTRACT, SIMILAR_CONTRACT

FIGURE, PROFILE = "gld_companies.dim_figure", "gld_companies.fct_company_profile"
RANK, SIMILAR = "gld_companies.fct_company_figure", "gld_companies.fct_similar_company"
CREDIT = "Source: SEC EDGAR"
NEIGHBOURS = 10  # similar companies for each company
IN_COMMON = 6  # Two companies are compared only with this many figures that both have,
SHARE = (
    0.75  # and with this part of the figures of the company itself. Else those with few figures seem like everybody.
)

_TEXT, _INT, _NUM = StringType(), IntegerType(), DoubleType()
_ID: Column = ("company_id", _TEXT, "Number of the company at the SEC (CIK). Joins to gld_filings.dim_company")
_COMPANY: Column = ("company", _TEXT, "Name of the company")
_TICKER: Column = ("ticker", _TEXT, "First ticker symbol. Empty: not known")
_INDUSTRY: Column = ("industry", _TEXT, "Industry. Empty: the details of the company were not loaded")

GOLD = {
    FIGURE: (
        _schema(
            [
                ("figure", _TEXT, "Name of the figure, and of its column in fct_company_profile"),
                ("title", _TEXT, "What it says"),
                ("topic", _TEXT, "size, growth, profit, money, spending, trading, insiders or events"),
                ("unit", _TEXT, "Unit of value"),
                ("better", _TEXT, "high or low, where most people would agree. Else empty"),
                ("source_table", _TEXT, "Table that it is worked out from"),
                ("pipeline", _TEXT, "Pipeline that loads this table"),
                ("year", _INT, "Year of the values"),
                ("companies", _INT, "Companies with a value"),
                ("median", _NUM, "Value of the company in the middle"),
            ],
            1,
        ),
        f"The figures of the company profiles, with the company in the middle. {CREDIT}",
        PROFILE_FIGURE_CONTRACT,
    ),
    PROFILE: (
        _schema(
            [_ID, _COMPANY, _TICKER, _INDUSTRY] + [(f.figure, _NUM, f"{f.title} ({f.unit})") for f in FIGURES],
            1,
        ),
        "Everything about a US listed company in one row: size, growth, profit, debts, spending, trading, insiders and "
        "bad news. To compare companies or find those with several properties. Each figure is of its newest year, see "
        f"dim_figure. Shares only of {LEAST:,} USD or more. Empty: not known. {CREDIT}",
        PROFILE_CONTRACT,
    ),
    RANK: (
        _schema(
            [
                _ID,
                ("figure", _TEXT, "Which figure. Joins to dim_figure"),
                _COMPANY,
                _TICKER,
                _INDUSTRY,
                ("year", _INT, "Year of the value"),
                ("value", _NUM, "Value, in the unit of dim_figure"),
                ("value_1y_before", _NUM, "Value of the year before, for figures of a year"),
                ("title", _TEXT, "What the figure says"),
                ("unit", _TEXT, "Unit of value"),
                *place_columns("company", _TEXT, _INT),
                ("rank_of_all", _INT, "1 is the company with the highest value, also where low is better"),
                ("companies", _INT, "Companies with a value"),
                ("percentile", _NUM, "Share of companies with a lower value, %. 50 is the middle"),
                ("rank_in_industry", _INT, "1 is the highest value of the industry"),
                ("companies_in_industry", _INT, "Companies of the industry with a value"),
            ],
            2,
        ),
        "How each US listed company ranks among all and in its industry, one row for each figure. What a "
        "company is best at: best_rank, what it is worst at: worst_rank, what is special about it: standing. "
        f"{CREDIT}",
        RANK_CONTRACT,
    ),
    SIMILAR: (
        _schema(
            [
                _ID,
                ("place_in_list", _INT, "1 is the most similar"),
                _COMPANY,
                ("similar_name", _TEXT, "Name of the similar company"),
                ("similar_company", _TEXT, "Number of the similar company. Joins to dim_company on company_id"),
                ("similar_industry", _TEXT, "Industry of the similar company. Empty: not loaded"),
                ("difference", _NUM, "Mean difference of their percentiles, 0 is the same"),
                ("figures", _INT, "Figures that both have"),
            ],
            2,
        ),
        f"The {NEIGHBOURS} companies whose figures are most like those of each company, by how they rank in all "
        f"figures that both have, at least {IN_COMMON} and {SHARE:.0%} of its own. Not by what they sell: see "
        f"similar_industry. {CREDIT}",
        SIMILAR_CONTRACT,
    ),
}


def _tables(figure: Figure) -> list[str]:
    return [TABLES[t] for t in figure.tables]


def build(ctx: StepContext) -> StepOutcome:
    """Work out every figure whose tables are there, then the profiles, the ranks and the similar companies."""
    if not ctx.catalog.table_exists(NEEDED):
        raise ValueError("Run the pipeline filings_medallion first: a profile needs the companies and their figures")
    figures = [f for f in FIGURES if all(ctx.catalog.table_exists(t) for t in _tables(f))]
    missing = sorted({f.pipeline for f in FIGURES} - {f.pipeline for f in figures})
    if missing:
        ctx.log(f"Not in the profiles, because these pipelines have not run: {', '.join(missing)}", "WARNING")
    con = duckdb.connect()
    for name in dict.fromkeys(["companies", *(t for f in figures for t in f.tables)]):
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
    names = "SELECT company_id, name AS company, ticker, industry FROM companies"
    pivot = ", ".join(f"max(value) FILTER (figure = '{f.figure}') AS {f.figure}" for f in FIGURES)
    queries = {
        FIGURE: "SELECT a.* REPLACE (nullif(better, '') AS better), max(r.year) AS year, "
        "max(r.companies) AS companies, median(r.value) AS median FROM about a JOIN ranked r USING (figure) "
        "GROUP BY ALL ORDER BY figure",
        PROFILE: f"SELECT * FROM ({names}) JOIN (SELECT company_id, {pivot} FROM ranked GROUP BY 1) "  # noqa: S608
        "USING (company_id) ORDER BY company_id",
        RANK: f"SELECT r.*, n.* EXCLUDE (company_id), a.title, a.unit, {places_sql('companies')} "  # noqa: S608
        f"FROM ranked r JOIN ({names}) n USING (company_id) JOIN about a USING (figure) ORDER BY company_id, figure",
    }
    ready = {ident: con.sql(query).to_arrow_table() for ident, query in queries.items()}
    columns = [f.figure for f in figures]
    ranks = ", ".join(f"max(percentile) FILTER (figure = '{n}') AS {n}" for n in columns)
    wide = con.sql(f"SELECT company_id, {ranks} FROM ranked GROUP BY 1 ORDER BY 1").to_arrow_table()  # noqa: S608
    con.register(
        "alike",
        similar(
            wide["company_id"].to_pylist(),
            np.column_stack([wide[n].to_numpy().astype(float) for n in columns]),
            key="company_id",
            other="similar_company",
            neighbours=NEIGHBOURS,
            in_common=IN_COMMON,
            share=SHARE,
        ),
    )
    ready[SIMILAR] = con.sql(
        f"WITH names AS ({names}) SELECT s.*, a.company, b.company AS similar_name, "  # noqa: S608
        "b.industry AS similar_industry FROM alike s JOIN names a USING (company_id) "
        "JOIN names b ON b.company_id = s.similar_company ORDER BY 1, 2"
    ).to_arrow_table()
    ensure_namespace(ctx.catalog, "gld_companies", {"comment": f"Gold: profiles of US listed companies. {CREDIT}"})
    # Everything is checked before the first table changes.
    for ident, data in ready.items():
        validate(ctx, ident, GOLD[ident][2], data)
    for ident, data in ready.items():
        schema, comment, _ = GOLD[ident]
        tbl = ensure_table(ctx.catalog, ident, schema, properties={"comment": comment})
        tbl.overwrite(conform(data, tbl), snapshot_properties={"olh.run_id": ctx.run_id})
    ctx.lineage(list(dict.fromkeys([COMPANIES, *(t for f in figures for t in _tables(f))])), list(GOLD))
    return StepOutcome(
        rows_in=ready[RANK].num_rows,
        rows_out=sum(data.num_rows for data in ready.values()),
        snapshot_id=ctx.catalog.load_table(PROFILE).current_snapshot().snapshot_id,
        message=f"{ready[PROFILE].num_rows} companies with {len(columns)} figures"
        + (f", without {', '.join(missing)}" if missing else ""),
    )


pipeline = Pipeline(
    name="company_profiles",
    title="US company profiles: Gold → Gold",
    description="Puts what the SEC pipelines know about each US listed company in one row: size, growth, profit, "
    "debts, research, payments to owners, trading, trades of insiders and bad news. Says how each company ranks among "
    "all and in its industry, and which companies are most like it. Loads nothing itself: run filings_medallion first, "
    "and trading_medallion and insiders_medallion for all figures.",
    domain="filings",
    example="Which companies are most like NVIDIA?",
    refresh=Refresh("0 10 * * 5"),
    joins=(
        Join(PROFILE, COMPANIES, "company_id"),
        Join(RANK, COMPANIES, "company_id"),
        Join(RANK, FIGURE, "figure"),
        Join(SIMILAR, COMPANIES, "company_id"),
        Join(SIMILAR, COMPANIES, "similar_company", "company_id"),
    ),
    topics=(
        "similar company",
        "similar companies",
        "companies like",
        "companies are like",
        "companies are most like",
        "like the company",
        "company profile",
        "profile of a company",
        "compare companies",
        "compare the companies",
        "rank in its industry",
        "ranks in its industry",
        "best in its industry",
        "profitable companies",
        "return on equity",
    ),
    params=[],
    steps=[Step("build", "Work out figures, ranks and similar companies", build, [NEEDED, COMPANIES], list(GOLD))],
)
