"""Contracts medallion pipeline: what the US government buys, from USAspending.gov → Bronze → Silver → Gold (ADR-0153).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_contracts.sums_raw``       sums as delivered, as text: by month, agency, industry, place and company
* ``slv_contracts.observations``   one checked sum for each fiscal year and code
* ``slv_contracts.rejects``        rows that were set aside, with the reason
* ``gld_contracts.dim_place``      location dimension: states, territories and countries where the work is done
* ``gld_contracts.dim_agency``, ``dim_industry``, ``dim_company``
* ``gld_contracts.fct_place_year``, ``fct_agency_year``, ``fct_industry_year``, ``fct_company_year``
* ``gld_contracts.fct_month``      all contracts by month
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pyarrow as pa
from openlakehouse.pipelines.base import Join, Pipeline, Refresh
from pyiceberg.schema import Schema
from pyiceberg.types import DateType, DoubleType, IntegerType, LongType, StringType

from . import transforms as sql
from .sectors import SECTORS, TERRITORIES
from .source import CONTRACTS, fiscal_year
from .spending import AMOUNT, CHANGE, COMPLETE, CREDIT, FIGURES, PARAMS, SEEN, YEAR, Spending, joined, schema, years

DIM_PLACE, PLACE = "gld_contracts.dim_place", "gld_contracts.fct_place_year"
DIM_AGENCY, AGENCY = "gld_contracts.dim_agency", "gld_contracts.fct_agency_year"
DIM_INDUSTRY, INDUSTRY = "gld_contracts.dim_industry", "gld_contracts.fct_industry_year"
DIM_COMPANY, COMPANY = "gld_contracts.dim_company", "gld_contracts.fct_company_year"
MONTH = "gld_contracts.fct_month"
_NOTE = f"Contracts only, without grants and loans, as promised in the year. {CREDIT}"

GOLD: dict[str, tuple[Schema, str]] = {
    DIM_PLACE: (
        schema(
            [
                ("place_code", StringType(), "US-VA for a state or territory, DEU for a country abroad"),
                ("place_name", StringType(), "Such as Virginia or Germany"),
                ("kind", StringType(), "state (with the capital, DC), territory or country (abroad)"),
                ("state_code", StringType(), "Two letters, such as VA. Empty abroad"),
                ("country_code", StringType(), "Three letters, such as DEU. USA for states and territories"),
                ("population", LongType(), "People at the census of 2020. Empty abroad"),
                *SEEN,
            ],
            key=1,
        ),
        f"Where the work for US government contracts is done. Join on place_code. {CREDIT}",
    ),
    DIM_AGENCY: (
        schema(
            [
                ("agency_code", StringType(), "Short name, such as DOD"),
                ("agency_name", StringType(), "Such as Department of Defense"),
                *SEEN,
            ],
            key=1,
        ),
        f"Parts of the US government that sign contracts. Join on agency_code. {CREDIT}",
    ),
    DIM_INDUSTRY: (
        schema(
            [
                ("industry_code", StringType(), "Code of the industry classification NAICS"),
                ("industry_name", StringType(), "Such as Aircraft Manufacturing"),
                ("sector", StringType(), "Such as Manufacturing or Construction"),
                *SEEN,
            ],
            key=1,
        ),
        f"Industries that the US government buys from. Join on industry_code. {CREDIT}",
    ),
    DIM_COMPANY: (
        schema(
            [
                ("uei", StringType(), "The US government's number of a registration"),
                ("registered_name", StringType(), "Name in the register, such as LOCKHEED MARTIN CORP"),
                (
                    "company",
                    StringType(),
                    "Name in capitals without Inc. or Corp., such as LOCKHEED MARTIN. A large company has several "
                    "registrations: group by this column",
                ),
                *SEEN,
            ],
            key=1,
        ),
        f"Companies with large US government contracts. Join on uei and group by company. {CREDIT}",
    ),
    PLACE: (
        schema(
            [
                joined("place_code", DIM_PLACE),
                *FIGURES,
                ("usd_per_person", DoubleType(), "Contracts for each person who lives there. Empty abroad"),
                *CHANGE,
            ],
            key=2,
        ),
        f"US government contracts by the place of the work and fiscal year. Join dim_place on place_code. {_NOTE}",
    ),
    AGENCY: (
        schema([joined("agency_code", DIM_AGENCY), *FIGURES, *CHANGE], key=2),
        f"US government contracts by agency and fiscal year. Join dim_agency on agency_code. {_NOTE}",
    ),
    INDUSTRY: (
        schema([joined("industry_code", DIM_INDUSTRY), *FIGURES, *CHANGE], key=2),
        "US government contracts by industry and fiscal year, the 200 largest of each year. Join dim_industry on "
        f"industry_code. {_NOTE}",
    ),
    COMPANY: (
        schema(
            [
                joined("uei", DIM_COMPANY),
                *FIGURES,
                ("size_rank", IntegerType(), "1 is the registration with the most in the year"),
                *CHANGE,
            ],
            key=2,
        ),
        "US government contracts by company and fiscal year since 2023, the 300 largest registrations of each year. "
        f"Join dim_company on uei, and add up by its column company. {_NOTE}",
    ),
    MONTH: (
        schema(
            [
                ("month", DateType(), "First day of the month"),
                YEAR,
                AMOUNT,
                ("so_far_usd", DoubleType(), "Sum since the start of the fiscal year in October. Never add months"),
                COMPLETE,
            ],
            key=1,
        ),
        f"All US government contracts by month. {_NOTE}",
    ),
}


def _queries(con: duckdb.DuckDBPyConnection, loaded: dt.date) -> dict[str, tuple[str, dict[str, Any]]]:
    con.register("sectors", pa.table({"prefix": list(SECTORS), "sector": list(SECTORS.values())}))
    return {
        DIM_PLACE: (sql.DIM_PLACE_SQL, {"territories": list(TERRITORIES)}),
        DIM_AGENCY: (sql.dim_sql("agency", "agency_code", "agency_name"), {}),
        DIM_INDUSTRY: (sql.DIM_INDUSTRY_SQL, {}),
        DIM_COMPANY: (sql.DIM_COMPANY_SQL, {}),
        PLACE: (sql.FACT_PLACE_SQL, {}),
        AGENCY: (sql.fact_sql("agency", "agency_code"), {}),
        INDUSTRY: (sql.fact_sql("industry", "industry_code"), {}),
        COMPANY: (sql.ranked_sql("company", "uei"), {}),
        MONTH: (sql.FACT_MONTH_SQL, {"loaded": loaded}),
    }


SPENDING = Spending("contracts", CONTRACTS, GOLD, _queries)
pipeline = Pipeline(
    name="contracts_medallion",
    title="US government contracts: Bronze → Silver → Gold",
    description="Loads what the US government buys, by agency, industry, company, month and place of the work, from "
    "the US Treasury's site USAspending.gov, and builds a location dimension of states and countries, shares, "
    "contracts for each person and yearly changes in Gold.",
    domain="contracts",
    example="Which companies got the most US government contracts in 2025?",
    refresh=Refresh("40 8 * * 1", params={"years": 3}),
    joins=(
        Join(PLACE, DIM_PLACE, "place_code"),
        Join(AGENCY, DIM_AGENCY, "agency_code"),
        Join(INDUSTRY, DIM_INDUSTRY, "industry_code"),
        Join(COMPANY, DIM_COMPANY, "uei"),
        Join(DIM_PLACE, "gld_countries.dim_country", "country_code"),
        Join(DIM_PLACE, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "government contract",
        "federal contract",
        "defense contract",
        "military contract",
        "contractor",
        "procurement",
        "government buy",
        "government buys",
        "public purchases",
        "awarded contracts",
        "usaspending",
        "pentagon",
    ),
    params=PARAMS,
    steps=SPENDING.steps("Build places, agencies, industries and companies with their years"),
    validate=lambda p: (years(p), None)[1],
)

__all__ = ["fiscal_year", "pipeline", "sql", "years"]
