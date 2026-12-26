"""The monthly figures that the pipeline loads: Eurostat's table, the line in it, and the possible values."""

from __future__ import annotations

from typing import NamedTuple


class Indicator(NamedTuple):
    name: str  # its column in fct_country_month
    table: str
    line: dict[str, str]
    topic: str
    unit: str
    title: str
    low: float
    high: float


PRICES, JOBS, YIELDS, INDUSTRY = "prc_hicp_minr", "une_rt_m", "irt_lt_mcby_m", "sts_inpr_m"


def _prices(name: str, group: str, title: str) -> Indicator:
    line = {"unit": "RCH_A", "coicop18": group}
    return Indicator(name, PRICES, line, "Prices", "% in a year", title, -60, 3000)


def _jobs(name: str, unit: str, age: str, label: str, title: str, high: float) -> Indicator:
    return Indicator(name, JOBS, {"unit": unit, "age": age}, "Jobs", label, title, 0, high)


INDICATORS = [
    _prices("inflation_pct", "TOTAL", "Consumer prices, change in a year"),
    _prices("core_inflation_pct", "TOT_X_NRG_FOOD", "Consumer prices without energy, food, alcohol and tobacco"),
    _prices("energy_inflation_pct", "NRG", "Consumer prices of energy"),
    _prices("food_inflation_pct", "FOOD", "Consumer prices of food, alcohol and tobacco"),
    _prices("services_inflation_pct", "SERV", "Consumer prices of services"),
    Indicator(
        *("price_index", PRICES, {"unit": "I25", "coicop18": "TOTAL"}, "Prices", "2025 = 100", "Consumer price index"),
        *(0, 1000),
    ),
    _jobs("unemployment_pct", "PC_ACT", "TOTAL", "% of the labour force", "Unemployment, seasonally adjusted", 60),
    _jobs(
        *("youth_unemployment_pct", "PC_ACT", "Y_LT25", "% of the labour force under 25"),
        *("Unemployment of people under 25, seasonally adjusted", 90),
    ),
    _jobs(
        "unemployed_thousand", "THS_PER", "TOTAL", "thousand people", "Unemployed people, seasonally adjusted", 50_000
    ),
    Indicator(
        *("bond_yield_pct", YIELDS, {"int_rt": "MCBY"}, "Interest", "% a year"),
        *("Yield of government bonds of about 10 years", -5, 60),
    ),
    Indicator(
        *("industrial_production_index", INDUSTRY, {"nace_r2": "B-D"}, "Industry", "2021 = 100"),
        *("Volume of industrial production, adjusted for season and calendar", 0, 1000),
    ),
]
# What each table is asked for, next to the lines of the figures: one kind of adjustment, and both sexes.
ALWAYS = {
    PRICES: {},
    JOBS: {"s_adj": "SA", "sex": "T"},
    YIELDS: {},
    INDUSTRY: {"s_adj": "SCA", "unit": "I21"},
}
TABLES = list(ALWAYS)
