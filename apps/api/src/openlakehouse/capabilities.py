"""Capability registry: what this build actually does. Drives UI gating and the capability matrix.

Status values: implemented (and covered by automated tests), partial, planned, unsupported.
Only mark something ``implemented`` when a test exercises it.
"""

from __future__ import annotations

from typing import Any


def _c(area: str, feature: str, status: str, milestone: str, note: str = "") -> dict[str, Any]:
    return {"area": area, "feature": feature, "status": status, "milestone": milestone, "note": note}


CAPABILITIES: list[dict[str, Any]] = [
    _c("lakehouse", "Iceberg tables in a Polaris REST catalog on S3 (RustFS)", "implemented", "M1"),
    _c("lakehouse", "Snapshots and time travel", "implemented", "M1"),
    _c("lakehouse", "Bronze/Silver/Gold namespaces", "implemented", "M1"),
    _c(
        "lakehouse",
        "Dev/test/prod catalog environments and table promotion",
        "implemented",
        "M2",
        "One Polaris catalog per environment with the same grants; runs, schedules, SQL (DuckDB) and the Data "
        "Explorer per environment; snapshot promotion, admin-only into prod (ADR-0034)",
    ),
    _c(
        "lakehouse",
        "Schema evolution",
        "implemented",
        "M1",
        "Pipelines and models add columns; engineers add, rename, widen and drop them on the Schema tab, see what that "
        "breaks and can go back (ADR-0094). Not for nested columns",
    ),
    _c(
        "lakehouse",
        "Table maintenance (compaction, snapshot expiry, orphan files)",
        "implemented",
        "M3",
        "Built-in table_maintenance pipeline (engineers, dry run by default, never auto-scheduled): snapshot "
        "expiry that keeps tagged/branch heads, orphan cleanup older than 72 h (floor 1 h), compaction with "
        "pyiceberg (lite) or Spark rewrite_data_files (full) (ADR-0021)",
    ),
    _c("sql", "Interactive SQL on DuckDB", "implemented", "M1"),
    _c("sql", "Query history, saved queries, CSV/Parquet export, cancellation", "implemented", "M1"),
    _c(
        "sql",
        "Trino distributed SQL",
        "implemented",
        "M3",
        "Full profile: engine=trino in the SQL service; read-only catalog for analysts, writer catalog for "
        "engineers, Polaris-enforced (ADR-0018). Cross-engine reads/writes verified against DuckDB and Spark",
    ),
    _c(
        "sql",
        "Spark",
        "implemented",
        "M3",
        "Full profile: Spark 4.1 + Iceberg 1.12 as a Spark Connect server and spark-submit job runner on the "
        "same Polaris tables (ADR-0018); not yet exposed in the UI or notebooks",
    ),
    _c("explorer", "Catalog browser, schema, preview, profile, snapshots", "implemented", "M1"),
    _c(
        "explorer",
        "How tables join",
        "implemented",
        "M3",
        "Named by pipelines and by the lookups of metrics, shown on each table and given to assistants (ADR-0134)",
    ),
    _c(
        "explorer",
        "Table lineage (pipeline-recorded) and OpenLineage events",
        "partial",
        "M2",
        "Recorded by built-in pipelines (table level); exported to Marquez in the full profile. Column lineage through "
        "SQL models (ADR-0095)",
    ),
    _c(
        "explorer",
        "Marquez lineage export",
        "implemented",
        "M2",
        "Full profile: every stored OpenLineage event is also POSTed to Marquez (OLH_OPENLINEAGE_URL); "
        "export failures are logged on the run and never fail it",
    ),
    _c(
        "sql",
        "Metrics defined once, for people, dashboards, the assistant and connected apps",
        "implemented",
        "M9",
        "One aggregate, split by columns of its table or of other tables, by time step and period (ADR-0096, 0103)",
    ),
    _c(
        "assistant",
        "Checked answers",
        "implemented",
        "M9",
        "An engineer confirms the query for a question; the assistant uses it and says so (ADR-0113)",
    ),
    _c(
        "assistant",
        "Offers to load data that is missing",
        "implemented",
        "M9",
        "When a question is about data that an installed pipeline would load, it proposes that run (ADR-0124)",
    ),
    _c(
        "assistant",
        "Ask from the Home page",
        "implemented",
        "M9",
        "A question box with questions that fit, and the goals of metrics (ADR-0112)",
    ),
    _c(
        "sql",
        "Goals on metrics",
        "implemented",
        "M9",
        "The value so far, the expected end of the period, and whether the goal will be reached (ADR-0111)",
    ),
    _c(
        "sql",
        "Forecasts of metrics",
        "implemented",
        "M9",
        "The method that was closest on the recent past, with its errors there as the range (ADR-0109)",
    ),
    _c(
        "sql",
        "Forecasts of any query",
        "implemented",
        "M9",
        "What comes next in rows with a date and a number, in the SQL editor and the assistant (ADR-0165)",
    ),
    _c(
        "sql",
        "Review of all metrics",
        "implemented",
        "M9",
        "Every metric in the last complete period next to its own history, the unusual ones first (ADR-0108)",
    ),
    _c(
        "sql",
        "Why a metric changed",
        "implemented",
        "M9",
        "Two periods compared in each dimension, to find the groups that made the difference (ADR-0104)",
    ),
    _c(
        "sql",
        "Alerts on metrics",
        "implemented",
        "M9",
        "A limit on a value or its change, or anything unusual, shown with what moved it (ADR-0097, 0105 to 0107)",
    ),
    _c(
        "assistant",
        "AI columns: labels, values and short texts from the text in a table",
        "implemented",
        "M9",
        "Pipeline ai_columns: the local model reads new and changed rows and writes a table of its own (ADR-0098)",
    ),
    _c(
        "assistant",
        "Load files by asking",
        "implemented",
        "M9",
        "Files added in the chat go to the landing zone; the assistant proposes the run that loads them (ADR-0102)",
    ),
    _c(
        "assistant",
        "Search rows by meaning",
        "implemented",
        "M9",
        "Vectors from the local embedding model in <table>_search, compared in DuckDB (ADR-0099)",
    ),
    _c("explorer", "Data quality results (Pandera contracts + built-in checks)", "implemented", "M2"),
    _c("pipelines", "Pipeline runs, steps, logs, history", "implemented", "M1"),
    _c("pipelines", "Incremental processing with watermarks", "implemented", "M1"),
    _c(
        "pipelines",
        "Cron schedules, backfills, retries with back-off, cancellation of queued runs",
        "implemented",
        "M2",
        "Built-in scheduler is the trigger authority in both profiles (ADR-0015, ADR-0017)",
    ),
    _c(
        "pipelines",
        "Dagster execution (full profile)",
        "implemented",
        "M2",
        "OLH_EXECUTOR=dagster: runs are launched as Dagster jobs (one op per step); the control plane stays "
        "the run of record. Dagster schedules/sensors are not used",
    ),
    _c(
        "pipelines",
        "Table-change triggers (upstream table commits)",
        "implemented",
        "M2",
        "Schedules with watch_tables fire when a watched Iceberg table gets a new snapshot; a run's own writes "
        "never re-fire it (ADR-0027)",
    ),
    _c(
        "pipelines",
        "File-arrival sensors (landing zone)",
        "implemented",
        "M2",
        "Schedules with watch_path (landing/<folder>/<glob>) run a pipeline once per new file, oldest first, "
        "never overlapping (ADR-0031)",
    ),
    _c(
        "pipelines",
        "Ingestion connectors (SQL, REST, files)",
        "implemented",
        "M2",
        "ingest_sql (PostgreSQL/MySQL), ingest_rest (paginated JSON APIs), ingest_file (CSV/JSON/Parquet and "
        "documents from landing zone, S3, HTTP) into Bronze; encrypted connection secrets. MySQL 8.4 tested end to end",
    ),
    _c(
        "pipelines",
        "Change data capture (PostgreSQL)",
        "implemented",
        "M2",
        "ingest_changes keeps a Bronze table equal to a PostgreSQL table through inserts, updates and deletions, from "
        "the database's own log (logical decoding), on a schedule and without another service (ADR-0200)",
    ),
    _c("pipelines", "Streaming ingestion", "planned", "M2"),
    _c(
        "pipelines",
        "SQL models (dbt-style transformations)",
        "implemented",
        "M2",
        "SELECT models per project with {{ ref() }} dependencies, built in DAG order by the sql_models pipeline; "
        "data tests run before the Iceberg table is written; full refresh with additive schema evolution; "
        "incremental models append or merge on a unique key; Transforms page (ADR-0026)",
    ),
    _c("workspace", "Projects", "implemented", "M1"),
    _c(
        "workspace",
        "Notebooks (Marimo)",
        "implemented",
        "M3",
        "Marimo editor per project behind platform auth (engineers), headless runs as the caller (all roles); "
        "notebook code reaches data only through the API with the user's own role (ADR-0019). JupyterLab: "
        "planned",
    ),
    _c(
        "workspace",
        "Projects as files in Git",
        "implemented",
        "M9",
        "SQL models, dashboards and notebooks of a project as text files: export, and import with the changes shown "
        "first, in the web app, the API and the command line (ADR-0087). A direct Git connection: planned",
    ),
    _c(
        "dashboards",
        "Dashboards and visualisations",
        "implemented",
        "M3",
        "Native dashboards: SQL/saved-query widgets (KPI, line, area, bar, scatter, map, table) rendered with "
        "Apache ECharts, typed parameters bound by the engine, refresh as the viewer's role with a Postgres "
        "result cache and optional cron refresh; Markets overview template on demand (ADR-0020). Superset: "
        "optional future",
    ),
    _c(
        "workspace",
        "History and undo for SQL models and dashboards",
        "implemented",
        "M9",
        "ADR-0084: every change keeps the version before it (the latest 50); go back from the History view, restore "
        "deleted ones, or ask the assistant to undo a change to a model",
    ),
    _c(
        "ml",
        "Experiment tracking and model registry (MLflow)",
        "implemented",
        "M4",
        "MLflow 3 server (Postgres backend, artifacts proxied to the RustFS mlflow/ prefix with a prefix-scoped "
        "identity), UI on a separate origin behind platform auth (viewer reads, engineer writes); Models page "
        "with run comparison; promotion to @champion by engineers, audited (ADR-0022)",
    ),
    _c(
        "ml",
        "Feature pipelines, training, batch inference",
        "implemented",
        "M4",
        "train_tabular (sklearn linear, random forest, LightGBM, XGBoost, CatBoost; embargoed time split, IC/RMSE/"
        "hit rate, Iceberg snapshot lineage, deterministic) and batch_inference (@champion to "
        "gld_ml.predictions_<model>); point-in-time feature join helper. CPU only",
    ),
    _c(
        "ml",
        "Models that answer yes or no, from text and numbers",
        "implemented",
        "M9",
        "train_tabular with a yes/no target gives probabilities in every model family; text columns, a row filter, "
        "what the result rests on, and a warning about a column that gives the answer away (ADR-0173)",
    ),
    _c(
        "ml",
        "Models that choose one of several labels",
        "implemented",
        "M9",
        "train_tabular with a text target gives the most likely label and the chance of each, measured against always "
        "naming the most common one; scoring, serving, checks and questions know labels (ADR-0183)",
    ),
    _c(
        "ml",
        "Open foundation model for tables",
        "implemented",
        "M9",
        "model_family=tabicl (TabICL, BSD-3-Clause): reads a sample of the rows and answers without training, good "
        "with few rows; weights of a fixed checksum, stored with each model (ADR-0177)",
    ),
    _c(
        "ml",
        "Automatic choice of the kind of model",
        "implemented",
        "M9",
        "model_family=best compares all families on the later training rows, trains the best and shows the comparison; "
        "the assistant proposes it (ADR-0178)",
    ),
    _c(
        "ml",
        "Checks of models on new data",
        "implemented",
        "M9",
        "check_model measures a model on rows newer than all it has seen, names moved inputs, compares it with the "
        "newest version and says when to train again (ADR-0179)",
    ),
    _c(
        "ml",
        "Questions to a trained model",
        "implemented",
        "M9",
        "answers for one case from what is known about it, averages over real rows for the rest and tells what "
        "moved the answer; on the Models page, for the assistant and for MCP clients (ADR-0180)",
    ),
    _c(
        "ml",
        "Ask the assistant for a model",
        "implemented",
        "M9",
        "propose_training: name a table and the column with the answer; the columns to learn from are chosen from the "
        "data, without those that tell the answer, and an engineer starts the run (ADR-0174)",
    ),
    _c(
        "ml",
        "Feature views and point-in-time training sets",
        "implemented",
        "M4",
        "Feature views over Iceberg tables (entity, event time, availability lag, TTL); build_training_set joins "
        "them onto labels with no future leakage into gld_ml.training_<name>; Features page (ADR-0033)",
    ),
    _c(
        "ml",
        "Online feature store",
        "implemented",
        "M4",
        "publish_features keeps the newest available values of each entity in the control-plane database; "
        "POST /api/features/online reads up to 500 entities of 20 views by key, with the right to read the source "
        "table checked each time; predict with lookup.online answers from it (ADR-0258)",
    ),
    _c(
        "ml",
        "Online model serving",
        "implemented",
        "M4",
        "POST /api/ml/models/{name}/predict by version or alias (default champion): instances or a feature-table "
        "lookup by entity and as-of read as the caller; pyfunc with the training signature, so results equal batch "
        "inference; LRU of 4 models in the API process, audited (ADR-0036). CPU only, no online key-value store",
    ),
    _c(
        "ml",
        "PyTorch training adapter and GPU training",
        "implemented",
        "M4",
        "pytorch-mlp family in train_tabular (deterministic on CPU, stored without pickle); GPU detection on the "
        "Models page; ./olh gpu enable builds CUDA PyTorch and reserves GPUs (ADR-0040; not CI-tested on GPUs)",
    ),
    _c(
        "domains",
        "Real exchange rates (markets)",
        "implemented",
        "M5",
        "markets_medallion: daily reference rates of the European Central Bank, features, symbols (ADR-0116)",
    ),
    _c(
        "domains",
        "Real weather data with a location dimension",
        "implemented",
        "M9",
        "weather_medallion: daily measurements of US cities from NOAA (public domain), values checked one by one, "
        "gld_weather.dim_location and gld_weather.fct_daily_weather, dashboard template (ADR-0115)",
    ),
    _c(
        "domains",
        "Real company filings with a company dimension",
        "implemented",
        "M9",
        "filings_medallion: years and quarters of all US listed companies from the SEC, impossible values set aside, "
        "gld_filings.dim_company, fct_company_year and fct_company_quarter, filings and events of large companies "
        "in fct_company_filing and fct_company_event, dashboard template (ADR-0117, ADR-0130, ADR-0148, ADR-0149)",
    ),
    _c(
        "domains",
        "Real data: countries of the world",
        "implemented",
        "M9",
        "countries_medallion: 27 yearly figures since 1960 from the World Bank, the location dimension "
        "gld_countries.dim_country, dim_indicator and two fact tables, dashboard template (ADR-0125)",
    ),
    _c(
        "domains",
        "Real data: interest rates of government bonds in the US and the euro area",
        "implemented",
        "M9",
        "yields_medallion: daily rates of the US Treasury since 1990 and of the ECB since 2004, "
        "gld_yields.dim_maturity, fct_rate_day and fct_curve_day with spreads and expected inflation, "
        "dashboard template (ADR-0123, ADR-0126)",
    ),
    _c(
        "domains",
        "List of all real data, loaded with one click",
        "implemented",
        "M9",
        "card Real data on Home and Pipelines, GET /pipelines/sources, questions for the assistant (ADR-0128)",
    ),
    _c(
        "domains",
        "What is new in the data, the most unusual first",
        "implemented",
        "M9",
        "card What is new in the data on Home, GET /pipelines/news and the assistant's whats_new: newest values of the "
        "numbers that pipelines name (Pipeline.headlines), with records and large moves (ADR-0160)",
    ),
    _c(
        "domains",
        "Real data kept up to date with one click",
        "implemented",
        "M9",
        "Keep up to date on the card Real data and propose_schedule of the assistant, from Pipeline.refresh (ADR-0129)",
    ),
    _c(
        "domains",
        "Real data: the US national debt",
        "implemented",
        "M9",
        "debt_medallion: the debt by day since 1993 and by security since 2001 from the US Treasury, "
        "gld_debt.dim_security, fct_debt_day, fct_security_month, fct_interest_month and every auction in "
        "fct_auction, dashboard template (ADR-0127, ADR-0131, ADR-0147)",
    ),
    _c(
        "domains",
        "Real data: the budget of the US government",
        "implemented",
        "M9",
        "budget_medallion: taxes, customs duties and spending by month since 2015, checked against the Treasury's "
        "totals, and the cash by day since 2005, gld_budget.dim_budget_line, fct_budget_month, fct_budget_total_month "
        "and fct_cash_day, dashboard template (ADR-0150)",
    ),
    _c(
        "domains",
        "Real data: European economies by month",
        "implemented",
        "M9",
        "europe_medallion: inflation, unemployment, bond yields and industrial production from Eurostat, "
        "gld_europe.dim_country, dim_indicator, fct_indicator_month and fct_country_month, dashboard template "
        "(ADR-0132)",
    ),
    _c(
        "domains",
        "Real data: electricity of every country by source",
        "implemented",
        "M9",
        "electricity_medallion: solar, wind, nuclear, coal and more, imports, clean share and CO2 from Ember, by year "
        "since 1985 and by month, gld_electricity.dim_country, dim_source, fct_source_year, fct_source_month, "
        "fct_country_year and fct_country_month, dashboard template (ADR-0135)",
    ),
    _c(
        "domains",
        "Real data: policy rates of central banks and inflation",
        "implemented",
        "M9",
        "central_banks_medallion: rates of 49 central banks by day and inflation of 63 countries by month from the "
        "Bank for International Settlements, gld_central_banks.dim_country, fct_rate_change and fct_country_month, "
        "house prices of 57 countries in fct_country_quarter (ADR-0144), dashboard template (ADR-0137)",
    ),
    _c(
        "domains",
        "Real data: banks of the United States and their failures",
        "implemented",
        "M9",
        "us_banks_medallion: 27,839 banks with their places, figures of insured banks by quarter since 2015 and every "
        "failure since 1934 from the FDIC, gld_us_banks.dim_bank, dim_state, fct_bank_quarter and fct_bank_failure, "
        "dashboard template (ADR-0140)",
    ),
    _c(
        "domains",
        "Real data: US house prices by state and city",
        "implemented",
        "M9",
        "house_prices_medallion: price indexes of every state and 410 cities by quarter since 1975 from the Federal "
        "Housing Finance Agency, gld_house_prices.dim_place, fct_place_quarter and fct_place_month, dashboard template "
        "(ADR-0143)",
    ),
    _c(
        "domains",
        "Real data: foreign holders of US securities",
        "implemented",
        "M9",
        "foreign_holdings_medallion: what 80 countries hold of US government debt, American stocks and bonds, and "
        "Americans of theirs, by month since 2020 from the US Treasury, gld_foreign_holdings.dim_country, "
        "fct_country_month and fct_sector_month, dashboard template (ADR-0146)",
    ),
    _c(
        "domains",
        "Real data: US government contracts",
        "implemented",
        "M9",
        "contracts_medallion: what the US government buys by agency, industry, company, month and place, from "
        "USAspending.gov, gld_contracts.dim_place, dim_agency, dim_industry, dim_company, a fact by year for each and "
        "fct_month, dashboard template (ADR-0153)",
    ),
    _c(
        "domains",
        "Real data: complaints about banks and lenders",
        "implemented",
        "M9",
        "complaints_medallion: complaints to the CFPB by company, product, state, problem and quarter since 2012, "
        "gld_complaints.dim_company, dim_product, dim_state, four facts by quarter, dashboard template (ADR-0156)",
    ),
    _c(
        "domains",
        "Real data: hedge funds, repo and money market funds",
        "implemented",
        "M9",
        "funding_medallion: US hedge funds by strategy, bets, lenders and stress tests, repo rates and volumes by day, "
        "and money market funds by month, from the Office of Financial Research, dashboard template (ADR-0158)",
    ),
    _c(
        "domains",
        "Real data: stress in financial markets by day",
        "implemented",
        "M9",
        "market_stress_medallion: the Financial Stress Index of the US Office of Financial Research for each trading "
        "day since 2000 with its five causes and three regions, how rare each day is, and the worst day of each "
        "year; dashboard template (ADR-0259)",
    ),
    _c(
        "domains",
        "Real data: large economies by month and the forecasts of the OECD",
        "implemented",
        "M9",
        "economies_medallion: inflation, unemployment, interest rates, growth, trade and confidence of 51 countries by "
        "month and quarter, forecasts by year, gld_economies.dim_economy, dashboard template (ADR-0159)",
    ),
    _c(
        "domains",
        "Real data: storms and their damage in the USA, and earthquakes worldwide",
        "implemented",
        "M9",
        "hazards_medallion: tornadoes, hurricanes, floods, hail and heat by county and month since 1996 with deaths "
        "and damage, earthquakes from magnitude 4.5, gld_hazards.dim_place, dashboard template (ADR-0161)",
    ),
    _c(
        "domains",
        "Real data: people, income, output and house prices of US counties",
        "implemented",
        "M9",
        "us_counties_medallion: every county and state by year since 1969, births, deaths and moves since 2021, "
        "gld_us_counties.dim_county, joins the storms by county, dashboard template (ADR-0162)",
    ),
    _c(
        "domains",
        "Real data: CO2 and greenhouse gases of every country",
        "implemented",
        "M9",
        "emissions_medallion: every country since 1750 by fuel, per person, by what people consume and the warming it "
        "caused, gld_emissions.dim_area with countries, the EU, the world, ships and planes, dashboard template "
        "(ADR-0163)",
    ),
    _c(
        "domains",
        "Real data: what the currencies of the world are worth",
        "implemented",
        "M9",
        "currencies_medallion: 147 currencies in dollars by month, effective exchange rates of 63 countries also after "
        "inflation, gld_currencies.dim_currency and dim_country, dashboard template (ADR-0164)",
    ),
    _c(
        "domains",
        "Real data: grants of the US government",
        "implemented",
        "M9",
        "grants_medallion: by state, agency, programme and recipient since 2008, with and without Medicaid, "
        "gld_grants.dim_place, dashboard template (ADR-0166)",
    ),
    _c(
        "domains",
        "Real data: what households, companies and governments owe",
        "implemented",
        "M9",
        "credit_medallion: 43 countries by quarter, as % of GDP and in dollars, what the debt costs, the credit gap, "
        "gld_credit.dim_country, dashboard template (ADR-0168)",
    ),
    _c(
        "domains",
        "Real data: every flight inside the USA",
        "implemented",
        "M9",
        "flights_medallion: half a million flights a month with delays, causes and cancellations, "
        "gld_flights.dim_airport with coordinates, dashboard template (ADR-0171)",
    ),
    _c(
        "domains",
        "Real data: every US small business loan and how it ended",
        "implemented",
        "M9",
        "loans_medallion: two million loans since 1991 by industry, state, lender and franchise, "
        "gld_loans.fct_age compares years fairly, borrowers are not stored, dashboard template (ADR-0172)",
    ),
    _c(
        "domains",
        "Real data: what Medicare and Medicaid spend",
        "implemented",
        "M9",
        "medicare_medallion: spending on 5,700 drugs by program, year, maker and newest quarter, and payments, kinds "
        "of care and hospital use of each state and county since 2014, dashboard template (ADR-0175)",
    ),
    _c(
        "domains",
        "Real data: money in US election campaigns",
        "implemented",
        "M9",
        "elections_medallion: what 33,500 candidates and 61,000 committees raised and spent since 2008, who paid for "
        "or against whom, races, made-up filings marked, no private donors, dashboard template (ADR-0176)",
    ),
    _c(
        "domains",
        "Real data: US road deaths and vehicle recalls",
        "implemented",
        "M9",
        "roads_medallion: 1.9 million deadly crashes since 1975 with place, hour, light, weather, alcohol and speed, "
        "who died, deaths by 100,000 people, and 30,600 recalls with models and defects, dashboard template (ADR-0181)",
    ),
    _c(
        "domains",
        "Real data: US air quality and measuring stations",
        "implemented",
        "M9",
        "air_medallion: the index of each county and day since 1980, 12 million, 21,000 measuring stations with their "
        "place, seven pollutants against their limits, change at the same stations, dashboard template (ADR-0184)",
    ),
    _c(
        "domains",
        "Real data: moves in the USA and incomes by county",
        "implemented",
        "M9",
        "moves_medallion: who moved from each county and state to each other one since 2012, with their income, age "
        "and income groups, and what people in each county earn, from tax returns, dashboard template (ADR-0186)",
    ),
    _c(
        "domains",
        "Real data: colleges in the USA and what graduates earn",
        "implemented",
        "M9",
        "colleges_medallion: every college since 1996 with place, students, prices, aid, completion and debt, "
        "and awards, debt and earnings by program and degree, dashboard template (ADR-0187)",
    ),
    _c(
        "domains",
        "Real data: health of US counties, causes of death and drug overdoses",
        "implemented",
        "M9",
        "health_medallion: 40 health measures of every county, death rates by cause, sex, age and state, and overdose "
        "deaths by month, drug, state and county, dashboard template (ADR-0189)",
    ),
    _c(
        "domains",
        "Real data: rules and executive orders of the US government",
        "implemented",
        "M9",
        "regulations_medallion: every rule and proposed rule since 2015 with agency, summary and dates, every "
        "presidential document since 1994, counts by agency, month and president, dashboard template (ADR-0193)",
    ),
    _c(
        "domains",
        "Real data: AI models, chips and data centers",
        "implemented",
        "M9",
        "ai_models_medallion: AI models with maker, size, access and capability, scores in tests, training, chips, "
        "data centers and supercomputers with their place, companies, dashboard template (ADR-0194)",
    ),
    _c(
        "domains",
        "Real data: fund holdings and trading activity from the SEC",
        "implemented",
        "M9",
        "holders_medallion: what every large investor holds, bought and sold by quarter, with investors as a location "
        "dimension; trading_medallion: volumes, cancelled, hidden and small trades of every US stock and fund since "
        "2012; both ask with the contact of the installation, two dashboard templates (ADR-0154, ADR-0155)",
    ),
    _c(
        "domains",
        "Real data: trades of insiders from the SEC",
        "implemented",
        "M9",
        "insiders_medallion: what directors, officers and large owners buy and sell of their own company since 2006, "
        "with companies, people and kinds of trades as dimensions; corrections replace what they correct, doubtful "
        "prices and repeated reports stay out of sums, no home addresses; a dashboard template (ADR-0195)",
    ),
    _c(
        "domains",
        "Real data: private offerings from the SEC",
        "implemented",
        "M9",
        "offerings_medallion: who raises money in the USA without a public offering since 2008, by industry, state and "
        "month, with issuers and industries as dimensions; only new money counts, funds stay apart from companies, "
        "nobody's name is stored; a dashboard template (ADR-0196)",
    ),
    _c(
        "domains",
        "Real data: a profile of every US county across domains",
        "implemented",
        "M9",
        "county_profiles: people, income, house prices, moves, air, roads, storms, health care and climate in one row "
        "for each county, its ranks, and the counties most like it, dashboard template (ADR-0188)",
    ),
    _c(
        "domains",
        "Real data: the climate of every US county since 1895",
        "implemented",
        "M9",
        "climate_medallion: temperature, rain and drought of 3,142 counties and 50 states by month from NOAA, against "
        "what is normal, with rank, trend and records of each county, dashboard template (ADR-0207)",
    ),
    _c(
        "domains",
        "Real data: businesses, jobs and wages by industry in every US county",
        "implemented",
        "M9",
        "businesses_medallion: County Business Patterns of the Census Bureau since 2012, by sector, group and industry "
        "for counties, states and the country, what a place is known for, dashboard template (ADR-0210)",
    ),
    _c(
        "domains",
        "Real data: new homes in every US county",
        "implemented",
        "M9",
        "homes_medallion: Building Permits Survey of the Census Bureau, counties since 1990 and states since 1980, and "
        "this year so far against the year before, houses and apartments, dashboard template (ADR-0211)",
    ),
    _c(
        "domains",
        "Real data: every nonprofit of the USA",
        "implemented",
        "M9",
        "nonprofits_medallion: the list of tax-exempt organizations of the IRS with field, revenue and assets, "
        "totals by state and field, without contact persons and streets, dashboard template (ADR-0212)",
    ),
    _c(
        "domains",
        "Real data: international football with a rating and a measured forecast",
        "implemented",
        "M9",
        "football_medallion: every match of men's national teams since 1872 (CC0), strength of each team, forecast "
        "of each match from earlier ones only and its error in each year, record of each two teams, scorers, dashboard "
        "template (ADR-0213)",
    ),
    _c(
        "domains",
        "Real data: war and organized violence",
        "implemented",
        "M9",
        "conflicts_medallion: every known event since 1989 with day, place, parties and deaths from UCDP (CC BY 4.0), "
        "up to last month with preliminary events marked, totals by country, year and parties, dashboard template "
        "(ADR-0215)",
    ),
    _c(
        "domains",
        "Real data: refugees, displaced people and asylum",
        "implemented",
        "M9",
        "refugees_medallion: who fled from which country to which since 1951, people displaced inside their country, "
        "returns, and requests for asylum with their decisions, from the UN Refugee Agency (CC BY 4.0), by country and "
        "year, half a year marked, dashboard template (ADR-0217)",
    ),
    _c(
        "domains",
        "Real data: what medicines cost US pharmacies",
        "implemented",
        "M9",
        "medicines_medallion: the price of 10,700 medicines in each month since November 2013 from the weekly lists of "
        "Medicaid (public domain), changes in one and five years of the same packages, brands against their generics, "
        "dashboard template (ADR-0228)",
    ),
    _c(
        "domains",
        "Real data: how Americans live",
        "implemented",
        "M9",
        "households_medallion: rent, incomes, poverty, jobs, homes, commutes, schooling and health insurance for each "
        "state, 650 cities and 520 metro areas in each year since 2021 and for every county, from the American "
        "Community Survey (public domain), with margins of error, dashboard template (ADR-0232)",
    ),
    _c(
        "domains",
        "Real data: security flaws of software and which are used in attacks",
        "implemented",
        "M9",
        "vulnerabilities_medallion: every CVE from the NVD with severity, maker, product and kind of mistake, use in "
        "attacks and by ransomware (CISA), probability of an attack (EPSS), dashboard template (ADR-0204)",
    ),
    _c(
        "domains",
        "Real data: a profile of every country across domains",
        "implemented",
        "M9",
        "country_profiles: people, ages, the forecast to 2050, economy, spending, debts, electricity, CO2, "
        "AI models, war, refugees and satellites in one row for each country, its ranks, and the countries most like "
        "it, dashboard template (ADR-0203, ADR-0243)",
    ),
    _c(
        "domains",
        "Real data: a profile of every US state",
        "implemented",
        "M9",
        "state_profiles: people, incomes, poverty, rent, jobs, health, safety and climate in one row for each state, "
        "its ranks, and the states most like it, dashboard template (ADR-0235)",
    ),
    _c(
        "domains",
        "Real data: how the planet changes",
        "implemented",
        "M9",
        "planet_medallion: temperature of the planet, its halves and belts since 1850, CO2, methane and nitrous oxide "
        "in the air, sea ice and sea level, one row for each year, dashboard template (ADR-0238)",
    ),
    _c(
        "domains",
        "Real data: population of the world to 2100",
        "implemented",
        "M9",
        "population_medallion: people, births, deaths, migration and ages of every country since 1950 and the UN's "
        "forecast to 2100 with its limits and scenarios, one row for each country, dashboard template (ADR-0240)",
    ),
    _c(
        "domains",
        "Real data: rockets, satellites and space debris",
        "implemented",
        "M9",
        "space_medallion: every launch into orbit since 1957 with a location dimension of launch sites, rockets and "
        "operators, every satellite and piece of debris, one row for each country, dashboard template (ADR-0241)",
    ),
    _c(
        "domains",
        "Real data: planets around other stars",
        "implemented",
        "M9",
        "exoplanets_medallion: every confirmed planet around another star from the NASA Exoplanet Archive with its "
        "star, method, size class and distance, discoveries by year and by telescope; dashboard template (ADR-0262)",
    ),
    _c(
        "domains",
        "Real data: who owns the wealth of the USA",
        "implemented",
        "M9",
        "wealth_medallion: wealth, stocks, homes and debts of US households since 1989 by wealth, income, age, "
        "generation, education and race, dashboard template (ADR-0244)",
    ),
    _c(
        "domains",
        "Real data: who enters the USA by land",
        "implemented",
        "M9",
        "borders_medallion: people, cars and trucks from Mexico and Canada by border crossing and month since 1996, "
        "crossings on the map, dashboard template (ADR-0247)",
    ),
    _c(
        "domains",
        "Real data: hurricanes since 1851",
        "implemented",
        "M9",
        "hurricanes_medallion: storms, tracks, landfalls by state and country, seasons against the normal and this "
        "season, dashboard template (ADR-0248)",
    ),
    _c(
        "domains",
        "Real data: what is in food",
        "implemented",
        "M9",
        "foods_medallion: 43 nutrients of 13,600 foods in 100 g and in a usual portion, weights of portions, groups of "
        "foods, dashboard template (ADR-0250)",
    ),
    _c(
        "domains",
        "Real data: daily money of the US government",
        "implemented",
        "M9",
        "government_cash_medallion: taxes, tariffs, Social Security, interest and 700 more lines by working day since "
        "2005, in themes that stay the same, dashboard template (ADR-0251)",
    ),
    _c(
        "domains",
        "Real data: occupations and AI",
        "implemented",
        "M9",
        "occupations_medallion: skills, tasks, software and education of 1,016 occupations, with the use of AI and "
        "robots in each, dashboard template (ADR-0253)",
    ),
    _c(
        "domains",
        "Real data: US mortgages",
        "implemented",
        "M9",
        "mortgages_medallion: every application since 2018 by year, state, purpose, kind of loan, race, ethnicity and "
        "sex, how often lenders say no, and the 100 largest lenders of each year, dashboard template (ADR-0257)",
    ),
    _c(
        "domains",
        "Real data: a profile of every US listed company across pipelines",
        "implemented",
        "M9",
        "company_profiles: size, growth, profit, debts, spending, trading, insiders and bad news in one row for each "
        "company, its ranks among all and in its industry, and companies like it, dashboard template (ADR-0198)",
    ),
    _c(
        "sql",
        "Places join by distance",
        "implemented",
        "M9",
        "distance_km on DuckDB and Trino; tables with coordinates say how to find what is near (ADR-0185)",
    ),
    _c(
        "domains",
        "Real data: farm goods by country from the USDA",
        "implemented",
        "M9",
        "agriculture_medallion: harvests, trade and stocks of about 60 goods in over 200 countries, in tonnes, "
        "gld_agriculture.dim_country, dim_product and fct_product_country_year, dashboard template (ADR-0122)",
    ),
    _c(
        "domains",
        "Real data: commodity prices from the World Bank",
        "implemented",
        "M9",
        "commodities_medallion: monthly prices of about 70 raw materials since 1960, every edition kept in Bronze, "
        "gld_commodities.dim_commodity and gld_commodities.fct_commodity_month, dashboard template (ADR-0121)",
    ),
    _c(
        "domains",
        "Real data: who holds US futures, from the CFTC",
        "implemented",
        "M9",
        "positions_medallion: weekly positions in about 400 markets, gld_positions.dim_market and "
        "gld_positions.fct_market_report, dashboard template (ADR-0120)",
    ),
    _c(
        "domains",
        "Crypto futures: daily prices and funding (read only)",
        "implemented",
        "M9",
        "crypto_medallion: public market data of Hyperliquid, gld_crypto.dim_coin and gld_crypto.fct_coin_day, "
        "open interest and funding at other exchanges by day, dashboard template; no key, no wallet, no orders "
        "(ADR-0118, ADR-0152)",
    ),
    _c(
        "domains",
        "Numerai Classic: medallion on the tournament data, training, batch scoring",
        "implemented",
        "M5",
        "numerai_medallion downloads the newest dates into this installation, validates them and builds per-era rank "
        "features for train_tabular and batch_inference; no Numerai data is in the repository (ADR-0119)",
    ),
    _c(
        "domains",
        "Numerai submissions",
        "partial",
        "M5",
        "numerai_submit is refused on every path: disabled unless OLH_NUMERAI_SUBMISSIONS_ENABLED is set, and this "
        "release has no upload client. Attempts are audited as pipeline runs (ADR-0023)",
    ),
    _c("domains", "Signals research", "planned", "M5", "Follow-up (ADR-0023): not started"),
    _c("domains", "Markets research beyond the reference pipeline", "planned", "M5", "Follow-up (ADR-0023)"),
    _c("compute", "Host CPU/memory/disk/GPU reporting, run queue", "implemented", "M1"),
    _c("compute", "Additional worker nodes", "planned", "M6"),
    _c("security", "Local users, argon2 password hashing, JWT sessions", "implemented", "M1"),
    _c("security", "Role-based access control in the API", "implemented", "M1"),
    _c("security", "Catalog-enforced read/write separation (Polaris principals)", "implemented", "M1"),
    _c(
        "security",
        "Per-user catalog principals",
        "implemented",
        "M6",
        "Interactive catalog access (Data Explorer, SQL, MCP) runs as the caller's own Polaris principal, scoped "
        "to their effective role; pipelines keep service principals (ADR-0035)",
    ),
    _c("security", "Audit log", "implemented", "M1"),
    _c(
        "security",
        "OIDC single sign-on (Keycloak or any OIDC provider)",
        "implemented",
        "M6",
        "Roles from provider groups at every sign-in (ADR-0032)",
    ),
    _c(
        "security",
        "SCIM provisioning and single logout",
        "implemented",
        "M6",
        "SCIM 2.0 users and groups at /api/scim/v2 (roles from groups); sign out ends every session and the "
        "provider session; OpenID Connect back-channel logout (ADR-0039)",
    ),
    _c(
        "security",
        "Restricted schemas",
        "implemented",
        "M9",
        "Admins hide the tables of a schema from viewers and analysts, and can share it with people or groups; "
        "enforced by the catalog for every engine (ADR-0086, ADR-0110, ADR-0114)",
    ),
    _c(
        "security",
        "Row-level security / column masking",
        "unsupported",
        "-",
        "Not enforceable consistently across engines yet; do not rely on UI hiding",
    ),
    _c("ops", "One-command deploy, health checks, persistent volumes", "implemented", "M1"),
    _c("ops", "Backup and restore", "implemented", "M1", "Isolated restore verified by scripts/acceptance.sh"),
    _c(
        "ops",
        "Rebuild a lost catalog",
        "implemented",
        "M9",
        "All tables with their history from the object storage, lists first, scripts/acceptance.sh loses it (ADR-0182)",
    ),
    _c(
        "ops",
        "Recovery runbook",
        "implemented",
        "M6",
        "docs/runbook.md: symptom-first recovery (disk, API start, sign-in, leaked credentials, catalog, storage, "
        "full restore); openlakehouse-api reset-password; every command it names is checked by a test",
    ),
    _c(
        "ops",
        "Versioned release images",
        "implemented",
        "M8",
        "Tag-driven release workflow pushes multi-platform (amd64 + arm64, ADR-0041) "
        "ghcr.io/<owner>/openlakehouse/<name>:<version> with SBOM and provenance; "
        "OLH_IMAGE_PREFIX deploys them (ADR-0029, docs/releasing.md). First release: 1.0.0",
    ),
    _c(
        "ops",
        "Vulnerability scanning of dependencies and images",
        "implemented",
        "M6",
        "scripts/vuln_scan.py: pip-audit on the Python lock, npm audit on the web lock, Grype on every image; fixable "
        "findings fail CI and block releases unless excepted with a reason and review date (ADR-0037)",
    ),
    _c(
        "ops",
        "OpenTelemetry tracing",
        "implemented",
        "M6",
        "OTLP spans for API requests, DuckDB statements, pipeline runs and steps (API and Dagster workers) and "
        "Polaris, one trace per request; ids and counts only, never SQL text; opt-in Jaeger via ./olh tracing "
        "enable (ADR-0038)",
    ),
    _c(
        "ops",
        "Notifications outside the platform",
        "implemented",
        "M6",
        "Failed runs and alerts are told by Slack, Mattermost, ntfy, e-mail or a signed webhook that an admin sets up, "
        "with a link and without data, and tried again when they do not arrive (ADR-0202)",
    ),
    _c(
        "ops",
        "Prometheus metrics and alert rules",
        "implemented",
        "M6",
        "GET /api/metrics (metrics token or admin): runs, queue, last run per pipeline, schedules, data-quality "
        "failures, scheduler, HTTP and SQL latency; bundled Prometheus with starter alerts in the full profile "
        "(ADR-0028). Grafana is not bundled (AGPL-3.0)",
    ),
    _c(
        "ai",
        "MCP server (read-only tools, resources and prompts for AI assistants)",
        "implemented",
        "M7",
        "ADR-0025: /api/mcp, API-token auth, reader catalog only, audited; olh:// metadata resources and "
        "explore_table / answer_with_sql prompts",
    ),
    _c(
        "ai",
        "OAuth 2.1 sign-in for MCP clients (connect an AI tool with your own account)",
        "implemented",
        "M9",
        "ADR-0051: discovery from the 401, Client ID Metadata Documents and registration, PKCE, consent page, "
        "resource-bound tokens, rotating refresh tokens, Settings > Connected apps",
    ),
    _c(
        "ai",
        "Agents request changes you approve (MCP write tools)",
        "implemented",
        "M9",
        "ADR-0052: opt-in request_pipeline_run / request_table_docs for OAuth-connected people with mcp:write; "
        "approved on the Assistant page and run as you; ADR-0054 adds request_schedule and request_model_tests; "
        "ADR-0060 adds request_sql_model and request_dashboard; ADR-0074 adds request_model_edit; "
        "ADR-0090 adds request_project_changes for several files of a project; "
        "ADR-0094 adds request_column_changes; "
        "ADR-0092 offers to build what an accepted change to SQL models touched; "
        "ADR-0056 always-allow rules for exact pipeline runs",
    ),
    _c(
        "ai",
        "Agent memory of your preferences (notes you confirm)",
        "implemented",
        "M9",
        "ADR-0057: the agent proposes notes, you click Remember (session only), notes reach later conversations; "
        "list and forget them on the Assistant page",
    ),
    _c(
        "ai",
        "Agent drafts SQL models from a question",
        "implemented",
        "M9",
        "ADR-0058: engineers' agents propose a checked model (project, name, refs, one SELECT); you click Create model",
    ),
    _c(
        "ai",
        "Agent proposes changes to SQL models as a diff",
        "implemented",
        "M9",
        "ADR-0061: shows removed columns and tests that would fail; you click Apply change; refused if the model "
        "changed meanwhile",
    ),
    _c(
        "ai",
        "Agent drafts dashboards from a question",
        "implemented",
        "M9",
        "ADR-0059: analysts' agents propose up to 6 widgets whose queries were run and chart fields checked; "
        "you click Create dashboard",
    ),
    _c(
        "ai",
        "Agent drafts notebooks from a question",
        "implemented",
        "M9",
        "ADR-0091: engineers' agents propose text, a checked query and a chart per step; the platform writes the code, "
        "never the model; you click Create notebook",
    ),
    _c(
        "ai",
        "Agent flags numbers it did not look up",
        "implemented",
        "M9",
        "ADR-0067: numbers in an answer are compared with the tool results; the model gets one chance to correct, then "
        "you see a warning. Sums that it works out itself are worked out again (ADR-0169)",
    ),
    _c(
        "ai",
        "Data quality issues across all tables, for people and agents",
        "implemented",
        "M9",
        "ADR-0066: checks whose latest result did not pass, on the home page and in the MCP tool list_quality_issues",
    ),
    _c(
        "ai",
        "Questions the assistant answers on a schedule",
        "implemented",
        "M9",
        "ADR-0069: asked by the scheduler as their owner, read-only, into one private conversation; "
        "ADR-0070: newest answers on the home page, and the assistant proposes a schedule",
    ),
    _c(
        "ai",
        "Failed runs explained without asking",
        "implemented",
        "M9",
        "ADR-0071: after the last attempt of a run nobody started by hand; local model only, as a viewer",
    ),
    _c(
        "ai",
        "Fixes for failed SQL models, proposed by the assistant",
        "implemented",
        "M9",
        "ADR-0073: from the run page, as a diff to apply; the engine plans every proposed model first",
    ),
    _c(
        "ai",
        "Failing pipelines in one list, for people and agents",
        "implemented",
        "M9",
        "ADR-0072: the latest finished run failed; on the home page and in the MCP tool list_failing_pipelines",
    ),
    _c(
        "ai",
        "What uses a table or column, for people and agents",
        "implemented",
        "M9",
        "ADR-0068: SQL models, dashboards, saved queries and pipelines that read it, on the Lineage tab and in the MCP "
        "tool table_usage; a model edit that removes columns shows what uses them",
    ),
    _c(
        "ai",
        "Agent proposes schedules, data tests and table descriptions",
        "implemented",
        "M9",
        "ADR-0065: engineers only, checked like the regular routes; you click to confirm; a description changed "
        "meanwhile is refused",
    ),
    _c(
        "ai",
        "Agent adds and changes dashboard widgets as proposals",
        "implemented",
        "M9",
        "ADR-0062: one widget at a time, unnamed settings stay, the query is run first; you click to apply; refused if "
        "the widget changed meanwhile",
    ),
    _c(
        "ai",
        "Faster first answers on a local model",
        "implemented",
        "M9",
        "ADR-0063: opening the Assistant page has the local model read its instructions and tools ahead of time; "
        "ADR-0076: only the rules for the tools it is offered",
    ),
    _c(
        "ai",
        "Agent evaluations: score a model on the agent's tasks",
        "implemented",
        "M9",
        "ADR-0055, ADR-0064: ./olh assistant eval runs the agent with the configured model on 31 cases with 3 wordings "
        "each (answers, diagnosis, proposals, prompt injection, refusals) over an in-memory lake; JSON report and "
        "score gate",
    ),
    _c(
        "ai",
        "MCP protocol 2026-07-28 (stateless) beside the older revisions",
        "implemented",
        "M9",
        "ADR-0053: no handshake, server/discover, routing headers checked against the body, cache hints; "
        "initialize still serves 2025-11-25, 2025-06-18 and 2025-03-26 clients",
    ),
    _c(
        "ai",
        "AI-assisted SQL and explanations (local LLM)",
        "implemented",
        "M7",
        "Opt-in (ADR-0030, ADR-0044): SQL editor Ask panel on open models, local first (Ollama tiers by host RAM "
        "via `./olh assistant enable`), then opted-in free cloud tiers with fallback. Sends the question and "
        "readable table schemas, never rows; suggestions are checked by the SQL guard and never executed",
    ),
    _c(
        "ai",
        "Workspace agent (multi-turn, tool-using)",
        "implemented",
        "M9",
        "ADR-0045: Assistant page; uses the read-only MCP tools the user's role allows, as the user, audited; "
        "ADR-0077: a query in an answer gets a card for the SQL editor; "
        "queries and pipeline runs come back as proposals the user approves; query results, and answers "
        "that rest on them, go only to the server at OLH_ASSISTANT_URL unless OLH_ASSISTANT_CLOUD_ROWS is set "
        "(ADR-0255); ADR-0047: tool steps stream live, conversations are saved "
        "per user",
    ),
    _c(
        "ai",
        "AI-drafted table documentation",
        "implemented",
        "M9",
        "ADR-0046: Schema tab drafts table and column descriptions from metadata only (never rows); data "
        "engineers review and save them as Iceberg docs in one metadata commit",
    ),
    _c(
        "ai",
        "AI-drafted data tests for SQL models",
        "implemented",
        "M9",
        "ADR-0048: model editor drafts data tests from the query and schemas (never rows); each is validated like "
        "a saved test and added to the editor; nothing is saved until an engineer saves the model",
    ),
    _c(
        "ai",
        "Semantic catalog search (local embeddings)",
        "implemented",
        "M9",
        "ADR-0049: local qwen3-embedding:0.6b ranks the caller's tables by meaning from metadata only; global "
        "search, /api/catalog/semantic-search, MCP find_tables. Vectors are kept in the control database and "
        "made in the background, and new tables are found by their words until then (ADR-0218). "
        "Shared words count as well, and alone without an embedding model (ADR-0229). "
        "The tools for drafts are read only when something is to be made or changed (ADR-0219). An answer "
        "does not rest on a rejected result (ADR-0221), nor say no before a look at the tables (ADR-0222), "
        "and makes what it promises (ADR-0224). A count taken for a yes or no is explained (ADR-0225), "
        "and money is no answer to how many (ADR-0226). The last step reads only what is new (ADR-0227). "
        "A local model that stopped is asked once more (ADR-0230). "
        "A sum over rows that a join repeats is found (ADR-0231). "
        "Both halves of a question get an answer (ADR-0233), and keys get their names (ADR-0234). "
        "The newest whole year counts when none is named, and each ranking has its own query (ADR-0236)",
    ),
]


# Rows whose availability depends on the deployment (profile), with the integration they need.
_RUNTIME_ROWS = {
    "Dagster execution (full profile)": "dagster",
    "Marquez lineage export": "marquez",
    "Trino distributed SQL": "trino",
    "Spark": "spark",
    "Notebooks (Marimo)": "notebooks",
    "Experiment tracking and model registry (MLflow)": "mlflow",
    "AI-assisted SQL and explanations (local LLM)": "assistant",
    "Workspace agent (multi-turn, tool-using)": "assistant",
    "AI-drafted table documentation": "assistant",
    "AI-drafted data tests for SQL models": "assistant",
    "Semantic catalog search (local embeddings)": "assistant",
}


def capabilities_with_runtime() -> list[dict[str, Any]]:
    """The static registry plus, on deployment-dependent rows, ``active`` (configured here) and a
    ``runtime`` object (executor, reachability). Other rows are returned unchanged."""
    from .integrations import status

    st = status()
    out = []
    for row in CAPABILITIES:
        kind = _RUNTIME_ROWS.get(row["feature"])
        if kind is None:
            out.append(row)
            continue
        if kind == "dagster":
            rt = {"executor": st["executor"], **st["dagster"]}
            active = st["executor"] == "dagster"
        elif kind == "assistant":
            from . import llm

            chain = llm.providers()
            rt = {
                "configured": bool(chain),
                "model": chain[0].model if chain else None,
                "providers": [c.name for c in chain],
            }
            active = rt["configured"]
        elif kind == "marquez":
            rt = {"endpoint": st["lineage_export"]["endpoint"], **st["lineage_export"]["marquez"]}
            active = st["lineage_export"]["configured"]
        else:
            rt = dict(st[kind])
            active = bool(rt["configured"])
        out.append({**row, "active": active, "runtime": rt})
    return out
