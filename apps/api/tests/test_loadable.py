"""Data that a pipeline could load, but nobody has (ADR-0124)."""

from __future__ import annotations

import pytest
from openlakehouse import loadable
from openlakehouse.pipelines.base import Pipeline, Step
from openlakehouse.pipelines.execution import discover_pipelines


@pytest.fixture
def installed(monkeypatch):
    """The real pipelines of the platform, and a set of the tables that exist."""
    tables: set[str] = set()
    found = discover_pipelines()
    monkeypatch.setattr(loadable, "runner", lambda: type("R", (), {"pipelines": found}))
    monkeypatch.setattr(loadable, "_exists", lambda ident: ident in tables)
    return tables


@pytest.mark.parametrize(
    "question, pipeline",
    [
        ("How much corn did Brazil harvest last year?", "agriculture_medallion"),
        ("Show me the copper and nickel prices since 2020", "commodities_medallion"),
        ("What was the price of gold in November?", "commodities_medallion"),
        ("What is Bitcoin's funding rate?", "crypto_medallion"),
        ("Which listed companies in Texas have the highest net income?", "filings_medallion"),
        ("Plot the EUR/USD exchange rates", "markets_medallion"),
        ("Load the Numerai tournament data", "numerai_medallion"),
        ("Are hedge funds long or short in crude oil futures?", "positions_medallion"),
        ("How much did it rain in Seattle? Compare the temperatures.", "weather_medallion"),
        ("Which counties of Texas are in a drought?", "climate_medallion"),
        ("What was the hottest year in Arizona since 1895?", "climate_medallion"),
        ("Where in the US has it got warmer the fastest?", "climate_medallion"),
        ("What industries is Clark, Nevada known for?", "businesses_medallion"),
        ("How many breweries are there in Colorado?", "businesses_medallion"),
        ("Which counties have the most jobs by industry?", "businesses_medallion"),
        ("Which counties got the most new homes this year?", "homes_medallion"),
        ("How many apartments were built in Texas?", "homes_medallion"),
        ("Are building permits falling?", "homes_medallion"),
        ("Which nonprofits have the most revenue?", "nonprofits_medallion"),
        ("How many charities are there in Texas?", "nonprofits_medallion"),
        ("What are the largest private foundations?", "nonprofits_medallion"),
        ("Which national football teams are the strongest today?", "football_medallion"),
        ("Who would win if Brazil played France at soccer?", "football_medallion"),
        ("Who scored the most goals at a World Cup?", "football_medallion"),
        ("In which countries did most people die in wars last year?", "conflicts_medallion"),
        ("How many civilians were killed in armed conflict in Sudan?", "conflicts_medallion"),
        ("Which countries host the most refugees?", "refugees_medallion"),
        ("Where did people from Syria seek asylum?", "refugees_medallion"),
        ("How many people are displaced inside Sudan?", "refugees_medallion"),
        ("Which brands cost the most compared with their generic?", "medicines_medallion"),
        ("What does insulin cost pharmacies?", "medicines_medallion"),
        ("How much do tenants pay?", "households_medallion"),
        ("Which city has the longest commute?", "households_medallion"),
        ("How many people are out of work in Austin?", "households_medallion"),
        ("Which state is the poorest?", "households_medallion"),
        ("How much has the world gotten warmer?", "planet_medallion"),
        ("Is the sea level rising faster?", "planet_medallion"),
        ("How much CO2 is in the air today?", "planet_medallion"),
        ("When will the world population peak?", "population_medallion"),
        ("Which countries have more deaths than births?", "population_medallion"),
        ("How many children per woman are born in Korea?", "population_medallion"),
        ("How many satellites does China have?", "space_medallion"),
        ("Which rocket fails most often?", "space_medallion"),
        ("How much space debris is there?", "space_medallion"),
        ("Which telescope found the most exoplanets?", "exoplanets_medallion"),
        ("How many planets around other stars are in the habitable zone?", "exoplanets_medallion"),
        ("How much money do you need to be in the top 1%?", "wealth_medallion"),
        ("How much of the wealth do baby boomers own?", "wealth_medallion"),
        ("Who owns stocks in the USA?", "wealth_medallion"),
        ("How many Canadians still drive into the USA?", "borders_medallion"),
        ("How many trucks cross the border with Mexico each month?", "borders_medallion"),
        ("Which port of entry is the busiest?", "borders_medallion"),
        ("How many hurricanes hit Louisiana?", "hurricanes_medallion"),
        ("Which vegetables have the most vitamin K?", "foods_medallion"),
        ("How many calories are in a banana?", "foods_medallion"),
        ("Foods with much protein and few calories", "foods_medallion"),
        ("How much does the US government spend on Social Security each month?", "government_cash_medallion"),
        ("Which occupations use AI the most?", "occupations_medallion"),
        ("What skills does an electrician need?", "occupations_medallion"),
        ("Which jobs can robots do?", "occupations_medallion"),
        ("In which states do lenders refuse mortgages the most often?", "mortgages_medallion"),
        ("Who are the largest mortgage lenders?", "mortgages_medallion"),
        ("How many people were denied a mortgage?", "mortgages_medallion"),
        ("How much has the US paid back in tariff refunds?", "government_cash_medallion"),
        ("Was this a busy hurricane season?", "hurricanes_medallion"),
        ("How strong was Katrina at landfall?", "hurricanes_medallion"),
        ("Are treasury yields rising?", "yields_medallion"),
        ("How much more do euro area bonds pay than last year?", "yields_medallion"),
        ("How high is the US national debt?", "debt_medallion"),
        ("Which country has the highest GDP per person?", "countries_medallion"),
        ("Compare the life expectancy in Japan and Sweden", "countries_medallion"),
        ("What is the unemployment in Europe this month?", "europe_medallion"),
        ("Compare youth unemployment in Spain and Greece", "europe_medallion"),
        ("What do bond yields say about the economy?", "yields_medallion"),
        ("Which countries make the most electricity from coal?", "electricity_medallion"),
        ("How fast does wind power grow in India?", "electricity_medallion"),
        ("Which central bank raised its rate last?", "central_banks_medallion"),
        ("Is the real interest rate of Japan below zero?", "central_banks_medallion"),
        ("Which bank failures cost the most?", "us_banks_medallion"),
        ("Which American banks have many uninsured deposits?", "us_banks_medallion"),
        ("In which states did house prices rise most?", "house_prices_medallion"),
        ("Which large companies had a cybersecurity incident this year?", "filings_medallion"),
        ("How big is the US budget deficit this year?", "budget_medallion"),
        ("How much does the US earn with customs duties?", "budget_medallion"),
        ("What was the yield at the last treasury auction?", "debt_medallion"),
        ("Which companies got the most government contracts?", "contracts_medallion"),
        ("What does the Pentagon buy, and from whom?", "contracts_medallion"),
        ("Which states get the most federal grants per person?", "grants_medallion"),
        ("How much does Medicaid cost in Texas?", "grants_medallion"),
        ("Which foreign holders of treasuries sold the most?", "foreign_holdings_medallion"),
        ("Which countries hold the most US government debt?", "foreign_holdings_medallion"),
        ("How much US debt does China hold? Which country holds the most?", "foreign_holdings_medallion"),
        ("Which banks have the most consumer complaints?", "complaints_medallion"),
        ("What do people complain about at Equifax?", "complaints_medallion"),
        ("Which hedge fund strategy has the most leverage?", "funding_medallion"),
        ("What is the interest rate in the repo market?", "funding_medallion"),
        ("How large are money market funds?", "funding_medallion"),
        ("How stressed are the financial markets now?", "market_stress_medallion"),
        ("Was the pandemic worse than the financial crisis for markets?", "market_stress_medallion"),
        ("What is the OECD's growth forecast for Japan?", "economies_medallion"),
        ("Where is consumer confidence falling?", "economies_medallion"),
        ("How much did industrial production change in Germany?", "economies_medallion"),
        ("Which county had the most tornadoes?", "hazards_medallion"),
        ("Where were the strongest earthquakes this year?", "hazards_medallion"),
        ("How much damage did hail do in Texas?", "hazards_medallion"),
        ("Which counties of Texas gained the most people last year?", "us_counties_medallion"),
        ("What is the income per person in Harris county?", "us_counties_medallion"),
        ("Which countries emit the most CO2 per person?", "emissions_medallion"),
        ("How much warming did the greenhouse gases of China cause?", "emissions_medallion"),
        ("Which currencies lost the most against the dollar this year?", "currencies_medallion"),
        ("Is the Swedish krona undervalued?", "currencies_medallion"),
        ("Which countries have the most household debt compared with GDP?", "credit_medallion"),
        ("How large is the credit gap of China?", "credit_medallion"),
        ("Which airline was late the most often last month?", "flights_medallion"),
        ("Which airport cancels the most flights?", "flights_medallion"),
        ("In which industries do small business loans fail the most often?", "loans_medallion"),
        ("Which franchises pay back their SBA loans?", "loans_medallion"),
        ("Which drugs does Medicare spend the most on?", "medicare_medallion"),
        ("Which super PACs spent the most in 2024?", "elections_medallion"),
        ("Which Senate race cost the most?", "elections_medallion"),
        ("In which states are the most pedestrians killed?", "roads_medallion"),
        ("Which car makers have the most vehicle recalls?", "roads_medallion"),
        ("Which counties had the most days of unhealthy air last year?", "air_medallion"),
        ("Did ozone go down since 1990?", "air_medallion"),
        ("Which states lost the most people to other states?", "moves_medallion"),
        ("Where do people who leave California go?", "moves_medallion"),
        ("Which are the richest counties?", "moves_medallion"),
        ("Which bachelor's degrees pay the most four years later?", "colleges_medallion"),
        ("How did tuition of public universities change since 2000?", "colleges_medallion"),
        ("Which college majors leave the most student debt?", "colleges_medallion"),
        ("Which counties are most like Travis, Texas?", "county_profiles"),
        ("How did deaths from fentanyl change in the last year?", "health_medallion"),
        ("Which counties have the most diabetes?", "health_medallion"),
        ("What are the leading causes of death?", "health_medallion"),
        ("Which proposed rules can people still comment on?", "regulations_medallion"),
        ("How many executive orders did each president sign?", "regulations_medallion"),
        ("Which open models are the best?", "ai_models_medallion"),
        ("How far are open language models behind closed ones?", "ai_models_medallion"),
        ("Which are the largest AI data centers?", "ai_models_medallion"),
        ("What are the best counties to live in?", "county_profiles"),
        ("Which vulnerabilities are used by ransomware?", "vulnerabilities_medallion"),
        ("How many critical CVEs did Cisco have this year?", "vulnerabilities_medallion"),
        ("Which countries are most like Portugal?", "country_profiles"),
        ("Show the country profile of Norway", "country_profiles"),
        ("Which states are most like Vermont?", "state_profiles"),
        ("Show the state profile of Texas", "state_profiles"),
        ("Which companies are most like Nvidia?", "company_profiles"),
        ("How does Pfizer rank in its industry?", "company_profiles"),
        ("Which prescription drugs became more expensive?", "medicare_medallion"),
        ("What are the largest holdings of Berkshire Hathaway?", "holders_medallion"),
        ("Which hedge funds bought Nvidia last quarter?", "holders_medallion"),
        ("What did insiders buy last month?", "insiders_medallion"),
        ("Which CEOs bought shares of their own company?", "insiders_medallion"),
        ("Which startups raised the most money?", "offerings_medallion"),
        ("How many new hedge funds were started last month?", "offerings_medallion"),
        ("Which stocks have the highest trading volume?", "trading_medallion"),
        ("Which ETFs are the most traded?", "trading_medallion"),
        ("How far did home prices fall after 2007?", "house_prices_medallion"),
    ],
)
def test_a_question_finds_the_pipeline_that_has_the_data(installed, question, pipeline):
    assert pipeline in [x["pipeline"] for x in loadable.fitting(question)]


@pytest.mark.parametrize(
    "question",
    [
        "How many orders are there in total?",
        "Which gold tables do we have?",
        "What is our net revenue in dollars?",
        "How many customers live in the US?",
        "Which pipelines failed last night?",
        "What was our refund rate last month?",
        "List the prices of our products",
        "",
    ],
)
def test_other_questions_get_no_hint(installed, question):
    assert loadable.fitting(question) == []


def test_loaded_data_is_not_offered_again(installed):
    question = "What does a government bond pay?"
    (found,) = loadable.fitting(question)
    assert found["would_build"] == ["gld_yields.dim_maturity", "gld_yields.fct_rate_day", "gld_yields.fct_curve_day"]
    installed.add("gld_yields.fct_rate_day")
    assert loadable.fitting(question) == []


def test_the_best_match_comes_first_and_the_list_is_short(monkeypatch):
    def pipeline(name: str, *topics: str) -> Pipeline:
        step = Step("s", "", lambda ctx: None, [], ["slv_x.t", f"gld_{name}.t"])
        return Pipeline(name, name, "", "x", [step], topics=topics)

    found = [
        pipeline("a", "corn"),
        pipeline("b", "corn", "corn price"),
        pipeline("c", "corn"),
        pipeline("d"),
        Pipeline("e", "", "", "x", [], topics=("corn",)),  # builds no Gold table, so nobody can tell if it has run
    ]
    monkeypatch.setattr(loadable, "runner", lambda: type("R", (), {"pipelines": {p.name: p for p in found}}))
    monkeypatch.setattr(loadable, "_exists", lambda ident: False)
    assert [x["pipeline"] for x in loadable.fitting("corn prices?")] == ["b", "a"]
    assert loadable.fitting("corn prices?")[0]["would_build"] == ["gld_b.t"]


def test_the_order_does_not_depend_on_how_the_plugins_are_found(monkeypatch):
    def pipe(name, *topics):
        return Pipeline(name, name, "", "x", [Step("s", "", lambda ctx: None, [], [f"gld_{name}.t"])], topics=topics)

    pipes = [pipe("a", "debt"), pipe("b", "debt"), pipe("c", "foreign holder of debt")]
    monkeypatch.setattr(loadable, "_exists", lambda ident: False)
    for found in (pipes, pipes[::-1]):
        by_name = {p.name: p for p in found}
        monkeypatch.setattr(loadable, "runner", lambda: type("R", (), {"pipelines": by_name}))  # noqa: B023
        hits = [x["pipeline"] for x in loadable.fitting("Which foreign holder of debt sold?")]
        assert hits == ["c", "a"]  # the longer topic says more


def test_words_meet_in_singular_and_plural_and_only_whole(installed):
    assert loadable.words("Bond yields, T-bills & currencies of the USS") == [
        *("bond", "yield", "t", "bill", "currency", "of", "the", "uss")
    ]
    assert loadable.matches("popcorn sales", ("corn",)) == 0
    assert loadable.matches("curves of the yield", ("yield curve",)) == 0


def test_both_searches_of_connected_apps_name_the_pipeline(control_db, installed, monkeypatch):
    from openlakehouse.routers import mcp
    from openlakehouse.security import Principal

    monkeypatch.setattr(mcp.catalog_routes, "search", lambda p, env, q: [])
    monkeypatch.setattr(mcp.catalog_routes, "semantic_search", lambda p, env, q, limit: [])
    viewer = Principal("1", "v", "viewer")
    for tool, key in (("search_catalog", "hits"), ("find_tables", "tables")):
        out = mcp.call_tool(viewer, {"name": tool, "arguments": {"query": "yield curve"}})["structuredContent"]
        assert out[key] == [] and [x["pipeline"] for x in out["not_loaded_yet"]] == ["yields_medallion"]
        assert mcp.call_tool(viewer, {"name": tool, "arguments": {"query": "orders"}})["structuredContent"] == {key: []}

    def down(ident: str) -> bool:
        raise ConnectionError("no catalog")

    monkeypatch.setattr(loadable, "_exists", down)  # a search still answers
    out = mcp.call_tool(viewer, {"name": "search_catalog", "arguments": {"query": "yield curve"}})
    assert out["structuredContent"] == {"hits": []}


def test_a_search_by_name_without_a_hit_says_which_tables_are_about_it(control_db, installed, monkeypatch):  # ADR-0242
    from openlakehouse.routers import mcp
    from openlakehouse.security import Principal

    table = {"namespace": "gld_population", "table": "fct_area", "comment": "People to 2100", "score": 0.7}
    by_name = [{"kind": "table", "namespace": "gld_population", "table": "fct_area"}]
    asked = []

    def about(p, env, q, limit):
        asked.append((q, limit))
        return [table]

    def ask(query: str) -> dict:
        call = {"name": "search_catalog", "arguments": {"query": query}}
        return mcp.call_tool(Principal("1", "v", "viewer"), call)["structuredContent"]

    monkeypatch.setattr(mcp.catalog_routes, "search", lambda p, env, q: by_name if q == "fct_area" else [])
    monkeypatch.setattr(mcp.catalog_routes, "semantic_search", about)
    assert ask("orders in 2050") == {"hits": [], "tables_on_this": [table]}
    assert ask("fct_area") == {"hits": by_name} and asked == [("orders in 2050", 3)]
    assert ask("x") == {"hits": []}  # too short to be about something

    def down(*a):
        raise ConnectionError("no model")

    monkeypatch.setattr(mcp.catalog_routes, "semantic_search", down)
    assert ask("orders in 2050") == {"hits": []}


def test_the_list_of_real_data_says_what_became_of_each(control_db, installed, monkeypatch):  # ADR-0128
    from datetime import UTC, datetime

    from openlakehouse.config import get_settings
    from openlakehouse.db import PipelineRun, session_scope

    def ran(pipeline: str, status: str, environment: str = "prod") -> None:
        at = datetime.now(UTC) if status in ("succeeded", "failed") else None
        with session_scope() as db:
            db.add(PipelineRun(pipeline=pipeline, status=status, environment=environment, triggered_by="t", params={}))
            db.flush()
            db.query(PipelineRun).filter_by(pipeline=pipeline, status=status).update({"finished_at": at})
            db.commit()

    def listed() -> dict[str, dict]:
        with session_scope() as db:
            return {x["pipeline"]: x for x in loadable.sources(db)}

    monkeypatch.delenv("OLH_SEC_CONTACT", raising=False)
    get_settings.cache_clear()
    installed.add("gld_weather.dim_location")
    ran("weather_medallion", "succeeded")
    ran("yields_medallion", "failed")
    ran("debt_medallion", "running")
    ran("countries_medallion", "succeeded", "dev")  # not where people look
    got = listed()
    assert {n: x["state"] for n, x in got.items() if x["state"] != "not_loaded"} == {
        "weather_medallion": "loaded",
        "yields_medallion": "failed",
        "debt_medallion": "loading",
    }
    assert got["weather_medallion"]["loaded_at"] and not got["yields_medallion"]["loaded_at"]
    assert got["debt_medallion"]["title"] == "US national debt"
    assert "OLH_SEC_CONTACT" in got["filings_medallion"]["blocked"]
    assert [n for n, x in got.items() if x["blocked"]] == [
        "filings_medallion",
        "holders_medallion",
        "insiders_medallion",
        "offerings_medallion",
        "trading_medallion",
    ]
    assert [n for n, x in got.items() if x["terms"]] == ["numerai_medallion"]
    monkeypatch.setenv("OLH_SEC_CONTACT", "Example Ltd data@example.com")
    get_settings.cache_clear()
    assert not listed()["filings_medallion"]["blocked"]
    get_settings.cache_clear()


def test_every_ready_made_dashboard_names_the_pipeline_that_fills_it(installed):
    from openlakehouse import dashboards

    known = loadable.runner().pipelines
    one = [t for t in dashboards.TEMPLATES.values() if "needs" not in t]
    assert {t["pipeline"] for t in one} == {n for n, p in known.items() if p.topics and n != "numerai_medallion"}
    assert all(t["pipeline"] in t["description"] for t in one)
    several = [t for t in dashboards.TEMPLATES.values() if "needs" in t]
    assert several and all(n in known and n in t["description"] for t in several for n in t["needs"])


def test_every_source_says_when_new_data_comes(installed):  # ADR-0129
    from datetime import UTC, datetime

    from openlakehouse.pipelines.cron import Cron, validate_timezone

    found = {n: p for n, p in discover_pipelines().items() if p.topics}
    assert len(found) >= 11
    times = set()
    for p in found.values():
        validate_timezone(p.refresh.timezone)
        assert Cron.parse(p.refresh.cron).next_after(datetime(2026, 12, 26, tzinfo=UTC), p.refresh.timezone)
        assert set(p.refresh.params) <= {x.name for x in p.params}, p.name
        times.add((p.refresh.cron, p.refresh.timezone))
    assert len(times) == len(found)  # no two at the same time


def test_a_refresh_keeps_the_choices_but_not_the_dates():  # ADR-0129
    weather = discover_pipelines()["weather_medallion"]
    last = {"days": 365, "start_date": "2020-01-01", "end_date": "2020-12-31", "stations": "USW00094728"}
    assert weather.refresh_params(last) == {"stations": "USW00094728", "days": 30}
    assert weather.refresh_params(None) == {"days": 30}
    filings = discover_pipelines()["filings_medallion"]
    assert filings.refresh_params({"years": 10, "end_year": 2020, "details": 300}) == {"years": 10}


def test_a_source_is_kept_up_to_date_by_its_schedule(control_db, installed, monkeypatch):  # ADR-0129
    from openlakehouse import drafts
    from openlakehouse.db import session_scope
    from openlakehouse.pipelines.runner import runner
    from openlakehouse.routers.orchestration import ScheduleIn, create_schedule
    from openlakehouse.security import Principal

    engineer = Principal("1", "e", "engineer")
    monkeypatch.setattr(runner(), "pipelines", discover_pipelines())

    def rates() -> dict:
        with session_scope() as db:
            return {x["pipeline"]: x for x in loadable.sources(db)}["markets_medallion"]

    plan = rates()["refresh"]
    assert plan == {
        "name": "Keep Markets up to date",
        "cron": "0 17 * * 1-5",
        "timezone": "Europe/Berlin",
        "params": {"days": 14},
    }
    assert rates()["schedule"] is None
    # The assistant takes the same schedule when nobody names a time, and the user's when somebody does.
    draft = drafts.check_schedule(engineer, {"pipeline": "markets_medallion"})
    assert {k: draft[k] for k in ("cron", "timezone", "params")} == {k: plan[k] for k in ("cron", "timezone", "params")}
    draft = drafts.check_schedule(engineer, {"pipeline": "markets_medallion", "cron": "0 8 * * *"})
    assert (draft["cron"], draft["timezone"], draft["params"]) == ("0 8 * * *", "UTC", {})
    with session_scope() as db:
        made = create_schedule(ScheduleIn(pipeline="markets_medallion", **plan), engineer, db)
        db.commit()
    got = rates()["schedule"]
    assert (got["id"], got["enabled"]) == (made.id, True)
    assert got["next_run_at"].replace(tzinfo=None) == made.next_run_at.replace(tzinfo=None)  # SQLite drops the zone


def test_every_source_has_a_question_that_is_about_its_data(installed):  # ADR-0128
    for p in discover_pipelines().values():
        if p.topics:
            assert p.example, p.name
            assert p.name in [x["pipeline"] for x in loadable.fitting(p.example)], p.example
