"""Grants medallion pipeline: what the US government gives to states, cities, universities and others, from
USAspending.gov → Bronze → Silver → Gold (ADR-0166).

Tables (all Iceberg, catalog-managed by Polaris):

* ``brz_grants.sums_raw``       sums as delivered, as text: by month, agency, programme, place and recipient
* ``slv_grants.observations``   one checked sum for each fiscal year and code
* ``slv_grants.rejects``        rows that were set aside, with the reason
* ``gld_grants.dim_place``      location dimension: states, territories and countries where the money is used
* ``gld_grants.dim_agency``, ``dim_program``, ``dim_recipient``
* ``gld_grants.fct_place_year``, ``fct_agency_year``, ``fct_program_year``, ``fct_recipient_year``
* ``gld_grants.fct_month``      all grants by month
"""

from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
from openlakehouse.pipelines.base import Join, Pipeline, Refresh
from pyiceberg.schema import Schema
from pyiceberg.types import DateType, DoubleType, IntegerType, LongType, StringType

from . import transforms as sql
from .sectors import TERRITORIES
from .source import GRANTS
from .spending import AMOUNT, CHANGE, COMPLETE, CREDIT, FIGURES, PARAMS, SEEN, YEAR, Spending, joined, schema, years

DIM_PLACE, PLACE = "gld_grants.dim_place", "gld_grants.fct_place_year"
DIM_AGENCY, AGENCY = "gld_grants.dim_agency", "gld_grants.fct_agency_year"
DIM_PROGRAM, PROGRAM = "gld_grants.dim_program", "gld_grants.fct_program_year"
DIM_RECIPIENT, RECIPIENT = "gld_grants.dim_recipient", "gld_grants.fct_recipient_year"
MONTH = "gld_grants.fct_month"
_NOTE = f"Grants only, without contracts, loans and payments to people, as promised in the year. {CREDIT}"
_RANK = ("size_rank", IntegerType(), "1 is the one with the most in the year")

GOLD: dict[str, tuple[Schema, str]] = {
    DIM_PLACE: (
        schema(
            [
                ("place_code", StringType(), "US-CA for a state or territory, KEN for a country abroad"),
                ("place_name", StringType(), "Such as California or Kenya"),
                ("kind", StringType(), "state (with the capital, DC), territory or country (abroad)"),
                ("state_code", StringType(), "Two letters, such as CA. Empty abroad"),
                ("country_code", StringType(), "Three letters, such as KEN. USA for states and territories"),
                ("population", LongType(), "People at the census of 2020. Empty abroad"),
                *SEEN,
            ],
            key=1,
        ),
        f"Where US government grants are used. Join on place_code. {CREDIT}",
    ),
    DIM_AGENCY: (
        schema(
            [
                ("agency_code", StringType(), "Short name, such as HHS"),
                ("agency_name", StringType(), "Such as Department of Health and Human Services"),
                *SEEN,
            ],
            key=1,
        ),
        f"Parts of the US government that give grants. Join on agency_code. {CREDIT}",
    ),
    DIM_PROGRAM: (
        schema(
            [
                ("program_code", StringType(), "Assistance Listing number, such as 93.778"),
                ("program_name", StringType(), "Such as Grants to States for Medicaid"),
                *SEEN,
            ],
            key=1,
        ),
        f"Programmes that US government grants belong to. Join on program_code. {CREDIT}",
    ),
    DIM_RECIPIENT: (
        schema(
            [
                ("uei", StringType(), "The US government's number of a registration"),
                ("recipient_name", StringType(), "Name in the register, such as NYS DEPARTMENT OF HEALTH"),
                *SEEN,
            ],
            key=1,
        ),
        f"Who gets large US government grants: mostly departments of the states. Join on uei. {CREDIT}",
    ),
    PLACE: (
        schema(
            [
                joined("place_code", DIM_PLACE),
                *FIGURES,
                ("usd_per_person", DoubleType(), "Grants for each person who lives there. Empty abroad"),
                (
                    "medicaid_usd",
                    DoubleType(),
                    "The part for Medicaid, the health insurance for people with low incomes. Empty abroad",
                ),
                ("other_usd", DoubleType(), "Grants without Medicaid"),
                ("other_usd_per_person", DoubleType(), "Grants without Medicaid for each person. Empty abroad"),
                *CHANGE,
            ],
            key=2,
        ),
        "US government grants by the place where they are used and fiscal year, with and without Medicaid. "
        f"Join dim_place on place_code. {_NOTE}",
    ),
    AGENCY: (
        schema([joined("agency_code", DIM_AGENCY), *FIGURES, *CHANGE], key=2),
        f"US government grants by agency and fiscal year. Join dim_agency on agency_code. {_NOTE}",
    ),
    PROGRAM: (
        schema([joined("program_code", DIM_PROGRAM), *FIGURES, _RANK, *CHANGE], key=2),
        "US government grants by programme and fiscal year, the 500 largest of each year. Join dim_program on "
        f"program_code. {_NOTE}",
    ),
    RECIPIENT: (
        schema([joined("uei", DIM_RECIPIENT), *FIGURES, _RANK, *CHANGE], key=2),
        "US government grants by who gets them and fiscal year since 2023, the 300 largest of each year. Join "
        f"dim_recipient on uei. {_NOTE}",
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
        f"All US government grants by month. {_NOTE}",
    ),
}


def _queries(con: duckdb.DuckDBPyConnection, loaded: dt.date) -> dict[str, tuple[str, dict[str, Any]]]:
    return {
        DIM_PLACE: (sql.DIM_PLACE_SQL, {"territories": list(TERRITORIES)}),
        DIM_AGENCY: (sql.dim_sql("agency", "agency_code", "agency_name"), {}),
        DIM_PROGRAM: (sql.dim_sql("program", "program_code", "program_name"), {}),
        DIM_RECIPIENT: (sql.dim_sql("recipient", "uei", "recipient_name"), {}),
        PLACE: (sql.FACT_GRANTS_PLACE_SQL, {}),
        AGENCY: (sql.fact_sql("agency", "agency_code"), {}),
        PROGRAM: (sql.ranked_sql("program", "program_code"), {}),
        RECIPIENT: (sql.ranked_sql("recipient", "uei"), {}),
        MONTH: (sql.FACT_MONTH_SQL, {"loaded": loaded}),
    }


SPENDING = Spending("grants", GRANTS, GOLD, _queries)
pipeline = Pipeline(
    name="grants_medallion",
    title="US government grants: Bronze → Silver → Gold",
    description="Loads what the US government gives to states, cities, universities and others, by agency, programme, "
    "recipient, month and place, from the US Treasury's site USAspending.gov, and builds a location dimension of "
    "states and countries, grants for each person with and without Medicaid, and yearly changes in Gold.",
    domain="contracts",
    example="Which states get the most federal grants for each person, without Medicaid?",
    refresh=Refresh("50 8 * * 1", params={"years": 3}),
    joins=(
        Join(PLACE, DIM_PLACE, "place_code"),
        Join(AGENCY, DIM_AGENCY, "agency_code"),
        Join(PROGRAM, DIM_PROGRAM, "program_code"),
        Join(RECIPIENT, DIM_RECIPIENT, "uei"),
        Join(DIM_PLACE, "gld_countries.dim_country", "country_code"),
        Join(DIM_PLACE, "gld_us_banks.dim_state", "state_code"),
    ),
    topics=(
        "federal grant",
        "government grant",
        "grants to states",
        "grants for each person",
        "grant money",
        "medicaid",
        "federal aid",
        "foreign aid",
        "highway money",
        "federal funding",
    ),
    params=PARAMS,
    steps=SPENDING.steps("Build places, agencies, programmes and recipients with their years"),
    validate=lambda p: (years(p), None)[1],
)
