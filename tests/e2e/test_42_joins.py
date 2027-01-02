"""The joins that the pipelines name (ADR-0134), checked on the rows of the sources."""

from __future__ import annotations

import pytest
from openlakehouse.pipelines.execution import discover_pipelines

LOADED = {
    "debt_medallion": "gld_debt",
    "budget_medallion": "gld_budget",
    "filings_medallion": "gld_filings",
    "commodities_medallion": "gld_commodities",
    "agriculture_medallion": "gld_agriculture",
    "countries_medallion": "gld_countries",
    "europe_medallion": "gld_europe",
    "electricity_medallion": "gld_electricity",
    "central_banks_medallion": "gld_central_banks",
    "us_banks_medallion": "gld_us_banks",
    "house_prices_medallion": "gld_house_prices",
    "foreign_holdings_medallion": "gld_foreign_holdings",
    "contracts_medallion": "gld_contracts",
    "grants_medallion": "gld_grants",
    "complaints_medallion": "gld_complaints",
    "funding_medallion": "gld_funding",
    "economies_medallion": "gld_economies",
    "hazards_medallion": "gld_hazards",
    "us_counties_medallion": "gld_us_counties",
    "emissions_medallion": "gld_emissions",
    "currencies_medallion": "gld_currencies",
    "credit_medallion": "gld_credit",
    "flights_medallion": "gld_flights",
    "loans_medallion": "gld_loans",
    "medicare_medallion": "gld_medicare",
    "elections_medallion": "gld_elections",
    "roads_medallion": "gld_roads",
    "air_medallion": "gld_air",
    "moves_medallion": "gld_moves",
    "colleges_medallion": "gld_colleges",
    "health_medallion": "gld_health",
    "regulations_medallion": "gld_regulations",
    "ai_models_medallion": "gld_ai",
    "vulnerabilities_medallion": "gld_vulnerabilities",
    "climate_medallion": "gld_climate",
    "businesses_medallion": "gld_business",
    "homes_medallion": "gld_homes",
    "nonprofits_medallion": "gld_nonprofits",
    "football_medallion": "gld_football",
    "conflicts_medallion": "gld_conflicts",
    "refugees_medallion": "gld_refugees",
    "medicines_medallion": "gld_medicines",
    "households_medallion": "gld_households",
    "planet_medallion": "gld_planet",
    "population_medallion": "gld_population",
    "space_medallion": "gld_space",
    "wealth_medallion": "gld_wealth",
    "borders_medallion": "gld_borders",
    "hurricanes_medallion": "gld_hurricanes",
    "foods_medallion": "gld_foods",
    "government_cash_medallion": "gld_government_cash",
    "occupations_medallion": "gld_occupations",
    "mortgages_medallion": "gld_mortgages",
    "market_stress_medallion": "gld_funding",
    "exoplanets_medallion": "gld_space",
    "holders_medallion": "gld_holders",
    "trading_medallion": "gld_trading",
    "insiders_medallion": "gld_insiders",
    "offerings_medallion": "gld_offerings",
}
TOGETHER = {  # read the tables of the others
    "county_profiles": "gld_places",
    "company_profiles": "gld_companies",
    "country_profiles": "gld_country_profiles",
    "state_profiles": "gld_state_profiles",
}
PARAMS = dict.fromkeys(  # as recorded
    ("contracts_medallion", "grants_medallion", "complaints_medallion"), {"years": 2, "end_year": 2025}
) | {
    **dict.fromkeys(
        ("holders_medallion", "trading_medallion", "insiders_medallion", "offerings_medallion"),
        {"quarters": 2, "end_year": 2026},
    ),
    "flights_medallion": {"months": 2, "end_month": "2026-10"},
    "elections_medallion": {"first_cycle": 2022},
    "roads_medallion": {"first_year": 2021},
    "air_medallion": {"first_year": 2020},
    "moves_medallion": {"first_year": 2021},
    "colleges_medallion": {"first_year": 2021},
}


@pytest.fixture(scope="module")
def loaded(users) -> None:
    eng = users["engineer"]
    there = {n["name"] for n in eng.ok("GET", "/catalog/namespaces")}
    for several in (LOADED, TOGETHER):
        runs = [
            eng.ok("POST", f"/pipelines/{p}/runs", json={"params": PARAMS.get(p, {})})["id"]
            for p, ns in several.items()
            if ns not in there
        ]
        for run in runs:
            eng.assert_succeeded(run)


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


def test_every_join_finds_its_rows(users, loaded):
    """Each key is there once in the dimension, and rows find it: all of them inside one source. Across two, some do:
    of prices, the recorded ones are only a few."""
    api = users["analyst"]
    checked = set()
    for ns in [n["name"] for n in api.ok("GET", "/catalog/namespaces") if n["name"].startswith("gld_")]:
        for t in api.ok("GET", f"/catalog/namespaces/{ns}/tables"):
            table = f"{ns}.{t['name']}"
            for j in api.ok("GET", f"/catalog/tables/{ns}/{t['name']}/joins"):
                if j["matches"] == "many":
                    continue
                other, key = f"lakehouse.{j['table']}", j["table_column"]
                assert sql(api, f"SELECT count(*) - count(DISTINCT {key}) FROM {other}") == [[0]], j
                ((given, found),) = sql(
                    api,
                    f"SELECT count(a.{j['column']}), count(b.{key}) "
                    f"FROM lakehouse.{table} a LEFT JOIN {other} b ON a.{j['column']} = b.{key}",
                )
                assert found and (found == given or not j["table"].startswith(f"{ns}.")), (
                    table,
                    j,
                    found,
                    given,
                )
                checked.add((table, j["table"]))
    assert {
        ("gld_agriculture.fct_product_country_year", "gld_agriculture.dim_country"),
        ("gld_agriculture.dim_country", "gld_countries.dim_country"),
        ("gld_agriculture.dim_product", "gld_commodities.dim_commodity"),
        ("gld_europe.dim_country", "gld_countries.dim_country"),
        ("gld_electricity.dim_country", "gld_countries.dim_country"),
        ("gld_central_banks.dim_country", "gld_countries.dim_country"),
        ("gld_central_banks.fct_country_quarter", "gld_central_banks.dim_country"),
        ("gld_us_banks.fct_bank_quarter", "gld_us_banks.dim_bank"),
        ("gld_us_banks.dim_bank", "gld_us_banks.dim_state"),
        ("gld_house_prices.fct_place_quarter", "gld_house_prices.dim_place"),
        ("gld_house_prices.dim_place", "gld_us_banks.dim_state"),
        ("gld_debt.fct_auction", "gld_debt.dim_security"),
        ("gld_budget.fct_budget_month", "gld_budget.dim_budget_line"),
        ("gld_filings.fct_company_event", "gld_filings.dim_event"),
        ("gld_filings.fct_company_event", "gld_filings.dim_company"),
        ("gld_filings.fct_company_filing", "gld_filings.dim_company"),
        ("gld_foreign_holdings.fct_country_month", "gld_foreign_holdings.dim_country"),
        ("gld_foreign_holdings.dim_country", "gld_countries.dim_country"),
        ("gld_contracts.fct_place_year", "gld_contracts.dim_place"),
        ("gld_contracts.fct_company_year", "gld_contracts.dim_company"),
        ("gld_contracts.dim_place", "gld_countries.dim_country"),
        ("gld_contracts.dim_place", "gld_us_banks.dim_state"),
        ("gld_grants.fct_place_year", "gld_grants.dim_place"),
        ("gld_grants.fct_program_year", "gld_grants.dim_program"),
        ("gld_grants.dim_place", "gld_us_banks.dim_state"),
        ("gld_complaints.fct_company_quarter", "gld_complaints.dim_company"),
        ("gld_funding.fct_strategy_quarter", "gld_funding.dim_strategy"),
        ("gld_funding.fct_repo_day", "gld_funding.dim_repo_market"),
        ("gld_economies.fct_economy_month", "gld_economies.dim_economy"),
        ("gld_economies.fct_newest", "gld_economies.dim_economy"),
        ("gld_hazards.fct_storm_month", "gld_hazards.dim_place"),
        ("gld_hazards.fct_earthquake", "gld_hazards.dim_place"),
        ("gld_hazards.dim_place", "gld_countries.dim_country"),
        ("gld_hazards.dim_place", "gld_us_banks.dim_state"),
        ("gld_hazards.dim_place", "gld_us_counties.dim_county"),
        ("gld_us_counties.fct_county_year", "gld_us_counties.dim_county"),
        ("gld_us_counties.dim_county", "gld_us_banks.dim_state"),
        ("gld_emissions.fct_area_year", "gld_emissions.dim_area"),
        ("gld_emissions.dim_area", "gld_countries.dim_country"),
        ("gld_currencies.fct_currency_month", "gld_currencies.dim_currency"),
        ("gld_currencies.fct_country_month", "gld_currencies.dim_country"),
        ("gld_currencies.dim_country", "gld_countries.dim_country"),
        ("gld_credit.fct_country_quarter", "gld_credit.dim_country"),
        ("gld_credit.dim_country", "gld_countries.dim_country"),
        ("gld_flights.fct_flight", "gld_flights.dim_airline"),
        ("gld_flights.fct_airport_month", "gld_flights.dim_airport"),
        ("gld_flights.dim_airport", "gld_us_banks.dim_state"),
        ("gld_loans.fct_loan", "gld_loans.dim_industry"),
        ("gld_loans.fct_lender_year", "gld_loans.dim_lender"),
        ("gld_medicare.fct_drug_year", "gld_medicare.dim_drug"),
        ("gld_medicare.fct_state_year", "gld_us_banks.dim_state"),
        ("gld_elections.fct_support_cycle", "gld_elections.dim_committee"),
        ("gld_elections.fct_candidate_cycle", "gld_us_banks.dim_state"),
        ("gld_roads.fct_recalled_model", "gld_roads.fct_recall"),
        ("gld_roads.fct_crash", "gld_us_banks.dim_state"),
        ("gld_climate.fct_county_month", "gld_us_counties.dim_county"),
        ("gld_climate.fct_state_year", "gld_us_banks.dim_state"),
        ("gld_business.fct_county_industry_year", "gld_us_counties.dim_county"),
        ("gld_business.fct_state_industry_year", "gld_business.dim_industry"),
        ("gld_homes.fct_county_this_year", "gld_us_counties.dim_county"),
        ("gld_nonprofits.fct_organization", "gld_nonprofits.dim_activity"),
        ("gld_football.fct_team_match", "gld_football.dim_team"),
        ("gld_football.dim_team", "gld_countries.dim_country"),
        ("gld_conflicts.fct_event", "gld_conflicts.dim_parties"),
        ("gld_conflicts.fct_country_year", "gld_countries.dim_country"),
        ("gld_refugees.fct_country_year", "gld_countries.dim_country"),
        ("gld_refugees.fct_origin_asylum", "gld_countries.dim_country"),
        ("gld_medicines.fct_medicine_month", "gld_medicines.dim_medicine"),
        ("gld_households.fct_county_year", "gld_us_counties.dim_county"),
        ("gld_state_profiles.fct_state_figure", "gld_state_profiles.dim_figure"),
        ("gld_state_profiles.dim_state", "gld_us_banks.dim_state"),
        ("gld_planet.fct_temperature_year", "gld_planet.dim_zone"),
        ("gld_population.fct_area_year", "gld_population.dim_area"),
        ("gld_population.dim_area", "gld_countries.dim_country"),
        ("gld_space.fct_launch", "gld_space.dim_site"),
        ("gld_space.fct_object", "gld_space.fct_launch"),
        ("gld_space.dim_site", "gld_countries.dim_country"),
        ("gld_wealth.fct_holding_quarter", "gld_wealth.dim_item"),
        ("gld_borders.fct_port_month", "gld_us_banks.dim_state"),
        ("gld_borders.fct_border_year", "gld_countries.dim_country"),
        ("gld_hurricanes.fct_landfall", "gld_countries.dim_country"),
        ("gld_hurricanes.fct_us_state", "gld_us_banks.dim_state"),
        ("gld_planet.fct_sea_ice_month", "gld_planet.dim_zone"),
        ("gld_households.fct_city_year", "gld_us_banks.dim_state"),
        ("gld_air.fct_county_day", "gld_air.dim_station"),
        ("gld_air.fct_station_year", "gld_air.dim_pollutant"),
        ("gld_moves.fct_county_year", "gld_moves.dim_county"),
        ("gld_moves.fct_state_move", "gld_us_banks.dim_state"),
        ("gld_colleges.fct_college", "gld_colleges.dim_college"),
        ("gld_health.fct_county_measure", "gld_health.dim_county"),
        ("gld_health.fct_usa_overdose_month", "gld_health.dim_drug"),
        ("gld_regulations.fct_document", "gld_regulations.dim_agency"),
        ("gld_regulations.fct_president_year", "gld_regulations.dim_president"),
        ("gld_ai.fct_score", "gld_ai.dim_benchmark"),
        ("gld_vulnerabilities.dim_flaw", "gld_vulnerabilities.dim_maker"),
        ("gld_vulnerabilities.fct_exploited", "gld_vulnerabilities.dim_flaw"),
        ("gld_ai.fct_training", "gld_ai.dim_hardware"),
        ("gld_colleges.fct_usa_program", "gld_colleges.dim_program"),
        ("gld_complaints.fct_state_quarter", "gld_complaints.dim_state"),
        ("gld_complaints.dim_state", "gld_us_banks.dim_state"),
    } <= checked


def ask(api, tool: str, **args) -> dict:
    r = api.c.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}},
        headers={"Accept": "application/json, text/event-stream"},
    )
    return r.json()["result"]["structuredContent"]


def test_an_assistant_is_told_with_the_columns(users, loaded):
    found = ask(users["viewer"], "describe_table", namespace="gld_agriculture", table="dim_country")
    assert {
        "column": "iso3",
        "table": "gld_countries.dim_country",
        "table_column": "country_code",
        "matches": "one",
    } in found["joins"]


def test_every_headline_has_one_value_for_each_period(users, loaded):
    """The numbers of "What is new in the data" (ADR-0160). A name that is not in the table would give no rows."""
    api = users["analyst"]
    heads = [h for name, p in discover_pipelines().items() if name in LOADED for h in p.headlines]
    assert len(heads) >= 25
    for h in heads:
        ((rows, periods),) = sql(
            api,
            f"SELECT count({h.value}), count(DISTINCT {h.period}) FROM lakehouse.{h.table} "
            f"WHERE ({h.where}) AND {h.value} IS NOT NULL",
        )
        assert rows == periods > 0, h


def test_the_unusual_news_come_first(users, loaded):
    found = users["analyst"].ok("GET", "/pipelines/news?limit=50")
    assert found and [n["score"] for n in found] == sorted((n["score"] for n in found), reverse=True)
    (japan,) = users["analyst"].ok("GET", "/pipelines/news?topic=central bank of Japan")
    assert japan["title"] == "Interest rate of the central bank of Japan" and japan["shown"].endswith("%")
    told = ask(users["analyst"], "whats_new", topic="central bank of Japan")["news"]
    assert [n["summary"] for n in told] == [japan["summary"]]


def test_an_assistant_that_mixes_up_codes_is_told(users, loaded):
    """The CH of the USDA is China, and the CH of ISO is Switzerland. The query runs, and is wrong."""
    wrong = (
        "SELECT a.country_name, w.country_name FROM lakehouse.gld_agriculture.dim_country a "
        "JOIN lakehouse.gld_countries.dim_country w ON w.iso2 = a.country_code WHERE a.country_code = 'CH'"
    )
    found = ask(users["analyst"], "run_sql", sql=wrong)
    assert found["rows"] == [["China", "Switzerland"]]
    assert "gld_agriculture.dim_country.iso3 = gld_countries.dim_country.country_code" in found["note"]
    right = ask(users["analyst"], "run_sql", sql=wrong.replace("w.iso2 = a.country_code", "w.country_code = a.iso3"))
    assert right["rows"] == [["China", "China"]] and "note" not in right


def test_both_tables_can_be_shown_at_once(users, loaded):
    """What **Query both** opens, although both tables have a column country_code."""
    out = users["analyst"].ok(
        "POST",
        "/sql/execute",
        json={
            "sql": "SELECT *\nFROM lakehouse.gld_agriculture.dim_country AS a\n"
            "JOIN lakehouse.gld_countries.dim_country AS b ON a.iso3 = b.country_code\nLIMIT 100",
            "engine": "duckdb",
        },
    )
    assert out["rows"] and len(out["columns"]) == len(out["rows"][0])


def test_a_dashboard_puts_three_sources_together(users, loaded, suffix):
    eng = users["engineer"]
    board = eng.ok("POST", "/dashboard-templates/food-and-prices", json={"name": f"Harvests {suffix}"})
    results = eng.ok("POST", f"/dashboards/{board['id']}/refresh", json={})["results"]
    assert {r["status"] for r in results.values()} == {"ok"}, results
    assert all(r["rows"] for r in results.values()), results
    (kg,) = [w["id"] for w in board["widgets"] if w["chart"]["type"] == "map"]
    assert results[kg]["rows"][0][0] == "USA"
