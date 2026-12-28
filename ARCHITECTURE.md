# Architecture

## Current deployment (lite profile, M1)

```mermaid
flowchart LR
  user([Browser]) -->|HTTP :8080| web[web<br/>nginx + React SPA]
  agent([SDK / scripts / tests]) -->|REST :8000| api
  web -->|/api proxy| api[api<br/>FastAPI control plane]
  api -->|SQLAlchemy| pg[(postgres 17<br/>openlakehouse db)]
  api -->|Iceberg REST + OAuth2| polaris[Apache Polaris 1.8<br/>Iceberg REST catalog]
  api -->|DuckDB iceberg ext / PyIceberg| polaris
  api -->|S3 with vended STS creds| rustfs[(RustFS 1.0<br/>S3 object storage)]
  polaris -->|JDBC| pgp[(postgres<br/>polaris db)]
  polaris -->|STS AssumeRole, metadata files| rustfs
```

| Service | Image | Port (host, 127.0.0.1) | Purpose |
|---|---|---|---|
| web | `openlakehouse/web` (nginx-unprivileged) | 8080 | Unified workspace UI; proxies `/api` |
| api | `openlakehouse/api` (python 3.13 slim) | 8000 | Control plane: auth, RBAC, catalog, SQL, pipelines, audit |
| polaris | `apache/polaris:1.10.0` | 8181 | Iceberg REST catalog, RBAC, credential vending |
| polaris-bootstrap | `apache/polaris-admin-tool:1.10.0` | – | One-shot realm/root bootstrap (idempotent) |
| rustfs | `rustfs/rustfs:1.0.7` | 9000 (S3), 9001 (console) | Object storage for the warehouse bucket |
| postgres | `postgres:17.12-alpine` | – (internal) | Metadata: `openlakehouse` (control plane), `polaris` (catalog), `mlflow` (tracking + registry) |
| notebooks | `openlakehouse/notebooks` (python 3.13 slim + marimo 0.25.1) | – (via web, host `OLH_NOTEBOOK_PORT` 8082) | marimo editor + notebook agent; internal network only (ADR-0019) |
| mlflow | `openlakehouse/mlflow` (python 3.13 slim + MLflow 3.19.0) | – (via web, host `OLH_MLFLOW_PORT` 8083) | Experiment tracking + model registry, artefact proxy to `s3://lakehouse/mlflow/`; internal `ml` network only (ADR-0022) |

All ports bind to `127.0.0.1` by default (`OLH_BIND`). Remote access must go through a TLS
reverse proxy (documented in M6); services speak plain HTTP on the internal network.

## Notebooks (lite profile, ADR-0019)

```mermaid
flowchart LR
  user([Browser]) -->|":8080 workspace (session token in sessionStorage)"| web
  user -->|":8082 /notebooks/ (HttpOnly olh_nb cookie)"| web[web nginx]
  web -->|auth_request /api/notebook-server/auth| api
  web -->|"Bearer marimo token, websocket"| nb[notebooks<br/>marimo edit :2718<br/>agent :2719]
  api -->|"files, runs (caller's notebook token)"| nb
  nb -->|"SDK: SQL/export as the user"| api
  subgraph internal network
    nb
  end
```
The notebook container has no platform credentials and sits on an internal-only network with `api` and `web`
(no internet, no Postgres/Polaris/RustFS). Notebook code authenticates to the API with a short-lived notebook
token of the user (the `olh_nb` cookie of the request that triggered the cell, or the caller's token for
headless runs) and is subject to that user's role, capped at engineer. Files live on the `notebooks-data`
volume, mounted only into the notebook container; the API forwards file operations to the agent.

## Machine learning (both profiles, ADR-0022)

```mermaid
flowchart LR
  user([Browser]) -->|":8080 Models page"| web
  user -->|":8083 /mlflow/ (HttpOnly olh_ml cookie)"| web[web nginx]
  web -->|"auth_request /api/ml/mlflow-auth<br/>(viewer reads, engineer writes)"| api
  web -->|"/mlflow/ (Authorization/Cookie stripped)"| mlflow[mlflow server :5000<br/>--serve-artifacts]
  api -->|"REST summaries, promote alias"| mlflow
  api -->|"train_tabular / batch_inference<br/>(in-process lite, Dagster full)"| mlflow
  mlflow -->|backend store| pg[(postgres: mlflow)]
  mlflow -->|"olh-mlflow user, mlflow/ prefix only"| rustfs[(rustfs: lakehouse/mlflow/)]
  api -->|"read Gold snapshot, append gld_ml.predictions_*"| polaris[Polaris / Iceberg]
  subgraph ml network - internal
    mlflow
  end
```
MLflow has no published port and runs no auth app: it is reachable only on the internal `ml` network (api,
Dagster services, web, postgres, rustfs). Browsers reach the UI through nginx on the ML origin, where every request
is checked against the platform session. Training reads one Iceberg snapshot through the platform catalog and
records it (MLflow dataset source `iceberg://<catalog>/<table>@<snapshot>`, Iceberg tag `ml_<model>_v<n>`).
Batch inference writes predictions as an ordinary Gold table with lineage from the features and the model version.
`packages/ml` (`openlakehouse-ml`) holds the pipelines, model families, metrics, time split and the point-in-time
join helper.

## Full profile additions (ADR-0017)

`./olh up --profile full` adds Dagster as the pipeline executor and Marquez as the OpenLineage
backend. The control plane stays the run of record and the only trigger authority (schedules,
retries, backfills); only dispatch changes.

```mermaid
flowchart LR
  api[api<br/>control plane + scheduler] -->|GraphQL launchRun / runsOrError / terminateRun| dweb[dagster-webserver]
  dweb -->|queued runs| dd[dagster-daemon<br/>QueuedRunCoordinator]
  dd -->|gRPC start run| dcode[dagster-code<br/>code location: one job per pipeline]
  dcode -->|run worker subprocess:<br/>claim → steps → finish| pg[(postgres<br/>openlakehouse db)]
  dcode -->|PyIceberg / DuckDB| polaris[Polaris + RustFS]
  dcode -->|OpenLineage HTTP| mq[marquez API]
  api -->|OpenLineage HTTP<br/>(in-process runs)| mq
  dweb & dd & dcode -->|instance storage| pgd[(postgres<br/>dagster db)]
  mq --> pgm[(postgres<br/>marquez db)]
  mweb[marquez-web] --> mq
```

| Service | Image | Port (host, `OLH_BIND`) | Purpose |
|---|---|---|---|
| db-init | `postgres:17.12-alpine` | – | One-shot: creates the `dagster`/`marquez` databases on existing volumes (idempotent) |
| dagster-code | `openlakehouse/api` (same image) | – | Dagster gRPC code location (`openlakehouse_dagster.definitions`); run workers execute here |
| dagster-webserver | `openlakehouse/api` | 3000 | Dagster UI + GraphQL used by the control plane |
| dagster-daemon | `openlakehouse/api` | – | Run queue (concurrency `OLH_MAX_CONCURRENT_RUNS`) and run monitoring |
| marquez | `marquezproject/marquez:0.51.1` | 5000 | OpenLineage backend (lineage API) |
| marquez-web | `marquezproject/marquez-web:0.51.1` | 3001 | Marquez lineage UI |

Execution flow: `PipelineRunner.dispatch` → `launchRun(job=<pipeline>, run_config.ops.olh_claim.run_id)`
→ daemon dequeues → code server spawns the run worker → `olh_claim` atomically moves the run
`queued → running` (refusing anything else) → one op per plugin step via the shared
`RunExecution.run_step` → `olh_finish`. A failing step records the failure and queues the retry before
the op fails. The scheduler reconciles launched runs with Dagster's run status every tick.

## Control plane modules (`apps/api/src/openlakehouse`)
- `config` – settings from `OLH_*` env vars.
- `db` + `migrations/` – SQLAlchemy models and Alembic migrations (applied at startup).
- `security` – argon2id passwords, HS256 JWT sessions, role hierarchy, audit log, Fernet secret encryption.
- `lakehouse.polaris` – Polaris management client; idempotent bootstrap of bucket, catalog, roles,
  grants and service principals; credential rotation.
- `lakehouse.catalog` – PyIceberg REST catalogs per access level; table metadata.
- `lakehouse.query` – DuckDB engines attached to Polaris, SQL guard, cancellation/timeouts.
- `lakehouse.engines` / `lakehouse.trino_engine` – per-engine Polaris principals and rendered engine
  secrets; Trino SQL guard, catalog routing and client (ADR-0018).
- `lakehouse.tables` – table creation with default properties (ADR-0002), schema evolution helpers.
- `pipelines.base` – plugin contract (Pipeline, Step, Param, StepContext).
- `pipelines.execution` – the step loop shared by both executors (atomic claim, step bookkeeping,
  quality + lineage + OpenLineage recording, failure with retry policy).
- `pipelines.runner` – dispatch: in-process thread pool (lite) or Dagster launch + reconciliation (full).
- `pipelines.scheduler` – cron schedules, delayed retries, backfills (trigger authority in both profiles).
- `pipelines.dagster_client` / `pipelines.openlineage` – Dagster GraphQL client; OpenLineage HTTP transport.
- `integrations` – cached reachability of Dagster/Marquez for health, capabilities and orchestration status.
- `notebooks` + `routers/notebooks` – notebook RBAC, notebook tokens/cookie, agent client (ADR-0019).
- `ml` + `routers/ml` – MLflow REST client and summaries, promotion (audited), ML UI cookie and the nginx access rules;
  `lakehouse.s3admin` – RustFS admin API (SigV4) for the prefix-scoped MLflow storage identity (ADR-0022).
- `dashboards` + `routers/dashboards` – dashboards, widgets, typed parameters, refresh with the caller's role and the
  SQL guard, Postgres result cache, scheduled refresh from the scheduler tick (ADR-0020). The web renders widgets
  with Apache ECharts (lazy chunk).
- `maintenance` – built-in `table_maintenance` pipeline: snapshot expiry (pyiceberg + file deletion), orphan-file
  cleanup, compaction via pyiceberg overwrite (lite) or `lakehouse.spark_engine` → Spark Connect
  `rewrite_data_files` (full); per-table history in `table_maintenance_log` (ADR-0021).
- `routers/*` – REST API (`/api/openapi.json`).
- `ops.objects` – S3 object backup/restore.

Domain plugins (`domains/*`) register pipelines via the `openlakehouse.pipelines` entry point.

- `domains/weather` (ADR-0115): real daily weather of US cities from NOAA (`brz_weather` → `slv_weather` with values set aside → the star schema
  `gld_weather.dim_location` and `gld_weather.fct_daily_weather`).
- `domains/filings` (ADR-0117): real yearly figures of US listed companies from the SEC (`brz_filings` → `slv_filings` with figures set aside → the
  star schema `gld_filings.dim_company`, `gld_filings.fct_company_year` and `gld_filings.fct_company_quarter`, ADR-0130;
  what happened to companies in `gld_filings.fct_company_filing`, `fct_company_event` and `dim_event`, ADR-0148).
- `domains/crypto` (ADR-0118): daily prices and funding of futures on Hyperliquid, read only (`brz_crypto` → `slv_crypto` → the star schema
  `gld_crypto.dim_coin` and `gld_crypto.fct_coin_day`), and by day the open interest of every coin and its funding at other exchanges (ADR-0152).
- `domains/positions` (ADR-0120): who holds US futures, from the CFTC (`brz_positions` → `slv_positions` with rows set aside → the star schema
  `gld_positions.dim_market` and `gld_positions.fct_market_report`).
- `domains/countries` (ADR-0125): yearly figures of every country from the World Bank (`brz_countries` with every edition → `slv_countries` → the location dimension
  `gld_countries.dim_country`, `gld_countries.dim_indicator` and two fact tables).
- `domains/debt` (ADR-0127): the US national debt from the US Treasury (`brz_debt` → `slv_debt` → `gld_debt.dim_security`, `gld_debt.fct_debt_day` and
  `gld_debt.fct_security_month`; the interest by month in `gld_debt.fct_interest_month`, ADR-0131; every auction in `gld_debt.fct_auction`, ADR-0147;
  the US budget in `gld_budget.dim_budget_line`, `fct_budget_month`, `fct_budget_total_month` and `fct_cash_day`, a pipeline of its own, ADR-0150).
- `domains/europe` (ADR-0132): monthly figures of European economies from Eurostat (`brz_europe` → `slv_europe` → `gld_europe.dim_country`, `gld_europe.dim_indicator`,
  `gld_europe.fct_indicator_month` and `gld_europe.fct_country_month`).
- `domains/electricity` (ADR-0135): electricity of every country by source from Ember (`brz_electricity` → `slv_electricity` → `gld_electricity.dim_country`,
  `gld_electricity.dim_source`, `gld_electricity.fct_source_year`, `fct_source_month`, `fct_country_year` and `fct_country_month`).
- `domains/centralbanks` (ADR-0137): policy rates and inflation from the Bank for International Settlements (`brz_central_banks` → `slv_central_banks` →
  `gld_central_banks.dim_country`, `gld_central_banks.fct_rate_change`, `fct_country_month` and, with house prices (ADR-0144), `fct_country_quarter`).
- `domains/banks` (ADR-0140): banks of the United States and their failures from the FDIC (`brz_us_banks` → `slv_us_banks` → `gld_us_banks.dim_bank`, `dim_state`,
  `gld_us_banks.fct_bank_quarter` and `fct_bank_failure`).
- `domains/housing` (ADR-0143): house prices of US states and cities from the FHFA (`brz_house_prices` → `slv_house_prices` → `gld_house_prices.dim_place`,
  `gld_house_prices.fct_place_quarter` and `fct_place_month`).
- `domains/holdings` (ADR-0146): who abroad holds American securities, from the US Treasury (`brz_foreign_holdings` → `slv_foreign_holdings` →
  `gld_foreign_holdings.dim_country`, `gld_foreign_holdings.fct_country_month` and `fct_sector_month`).
- `domains/contracts` (ADR-0153): what the US government buys, from whom and where, from USAspending.gov (`brz_contracts` → `slv_contracts` →
  `gld_contracts.dim_place`, `dim_agency`, `dim_industry`, `dim_company`, a fact by year for each, and `fct_month`).
  It also has `grants_medallion` (ADR-0166): what the US government gives, with the same steps (`spending.py`; `brz_grants` → `slv_grants` →
  `gld_grants.dim_place`, `dim_agency`, `dim_program`, `dim_recipient`, a fact by year for each, and `fct_month`).
- `domains/complaints` (ADR-0156): complaints about US banks, credit bureaus and lenders from the CFPB (`brz_complaints` → `slv_complaints` →
  `gld_complaints.dim_company`, `dim_product`, `dim_state`, and a fact by quarter for companies, states, problems and products).
- `domains/funding` (ADR-0158): hedge funds, the repo market and money market funds from the US Office of Financial Research (`brz_funding` → `slv_funding` →
  `gld_funding.dim_strategy`, `dim_repo_market`, five facts by quarter, `fct_repo_day` and `fct_money_fund_month`).
- `domains/economies` (ADR-0159): large economies by month and quarter, and the forecasts of the OECD's newest Economic Outlook (`brz_economies` → `slv_economies` →
  `gld_economies.dim_economy`, `fct_economy_month`, `fct_economy_quarter`, `fct_outlook_year`, `fct_newest`). `dim_economy` joins `gld_countries.dim_country`.
- `domains/hazards` (ADR-0161): storms in the USA with deaths and damage by county and month, and earthquakes worldwide (`brz_hazards` → `slv_hazards` → `gld_hazards.dim_place`,
  `fct_storm_month`, `fct_severe_storm`, `fct_earthquake`, `fct_twelve_months`). `dim_place` joins `gld_countries.dim_country` and `gld_us_banks.dim_state`.
- `domains/counties` (ADR-0162): people, income, output and house prices of every US county and state by year (`brz_us_counties` → `slv_us_counties` → `gld_us_counties.dim_county`,
  `fct_county_year`, `fct_state_year`). `gld_hazards.dim_place` joins `dim_county`.
- `domains/centralbanks` also has `currencies_medallion` (ADR-0164): what every currency is worth in dollars and against all trading partners (`brz_currencies` → `slv_currencies` →
  `gld_currencies.dim_currency`, `dim_country`, `fct_currency_month`, `fct_country_month`).
- `domains/centralbanks` also has `credit_medallion` (ADR-0168): what households, companies and governments owe (`brz_credit` → `slv_credit` → `gld_credit.dim_country`,
  `fct_country_quarter`).
- `domains/health` (ADR-0189): health measures of every US county, causes of death and overdoses by month (`brz_health` → `slv_health` → `gld_health.dim_county`, `dim_measure`, `dim_drug`, `dim_cause`,
  `fct_county_measure`, `fct_state_measure`, `fct_usa_overdose_month`, `fct_state_overdose_month`, `fct_county_overdose_month`, `fct_usa_death_rate`, `fct_state_death_rate`).
- `domains/regulations` (ADR-0193): rules, proposed rules and presidential documents of the US government (`brz_regulations` → `slv_regulations` → `gld_regulations.dim_agency`, `dim_kind`, `dim_president`,
  `fct_document`, `fct_document_agency`, `fct_agency_year`, `fct_usa_month`, `fct_president_year`).
- `domains/aimodels` (ADR-0194): AI models, benchmarks, chips, data centers and companies (`brz_ai` → `slv_ai` → `gld_ai.dim_model`, `fct_organization`, `dim_hardware`, `dim_benchmark`, `dim_company`,
  `dim_data_center`, `fct_cluster` and ten fact tables).
- `domains/climate` (ADR-0207): temperature, rain and drought of every US county and state in each month since 1895 (`brz_climate` → `slv_climate` → `gld_climate.fct_county_month`, `fct_county_year`, `fct_county_climate`, and the same for states and the country).
- `domains/businesses` (ADR-0210): businesses, jobs and wages by industry in every US county and state since 2012 (`brz_business` → `slv_business` → `gld_business.dim_industry`, `fct_county_year`, `fct_county_sector_year`, `fct_county_industry_year`, and the same for states and the country).
- `domains/homes` (ADR-0211): new homes by building permits in every US county since 1990 and state since 1980, and this year so far (`brz_homes` → `slv_homes` → `gld_homes.fct_county_year`, `fct_county_this_year`, and the same for states and the country).
- `domains/nonprofits` (ADR-0212): the two million tax-exempt organizations of the USA with their field, revenue and assets, from the IRS, without contact persons and streets (`brz_nonprofits` → `slv_nonprofits` → `gld_nonprofits.fct_organization`, `dim_activity`, `fct_state_field`, `fct_field_year`).
- `domains/football` (ADR-0213): every match of men's national football teams since 1872 with goals and shootouts, a strength rating, and forecasts that are measured (`brz_football` → `slv_football` → `gld_football.dim_team`, `fct_match`, `fct_team_match`, `fct_pair`, `fct_goal`, `fct_scorer`, `fct_year`).
- `domains/conflicts` (ADR-0215): every known event of war and organized violence since 1989 with day, place, parties and deaths, from the Uppsala Conflict Data Program (`brz_conflicts` → `slv_conflicts` → `gld_conflicts.dim_parties`, `fct_event`, `fct_country_year`, `fct_parties_year`).
- `domains/refugees` (ADR-0217): who fled from which country to which since 1951, who is displaced inside a country, and how requests for asylum were decided, from the UN Refugee Agency (`brz_refugees` → `slv_refugees` → `gld_refugees.fct_origin_asylum`, `fct_country_year`).
- `domains/medicines` (ADR-0228): what US pharmacies pay for each medicine since 2013, how that changed, and what a brand costs against its generic, from the price lists of Medicaid (`brz_medicines` → `slv_medicines` → `gld_medicines.dim_medicine` and `fct_medicine_month`).
- `domains/households` (ADR-0232): rent, incomes, poverty, jobs, homes, commutes, schooling, health insurance and birthplace of the people in the USA, each state, city and metro area by year since 2021, and in every county, from the American Community Survey (`brz_households` → `slv_households` → `gld_households.fct_state_year`, `fct_city_year`, `fct_metro_year`, `fct_county_year` and `fct_usa_year`).
- `domains/planet` (ADR-0238): temperature of the planet, its halves and belts since 1850, CO2, methane and nitrous oxide in the air, sea ice and sea level (`brz_planet` → `slv_planet` → `gld_planet.dim_zone`, `fct_year`, `fct_temperature_year`, `fct_temperature_month`, `fct_gas_month`, `fct_sea_ice_month` and `fct_sea_level_month`).
- `domains/population` (ADR-0240): people, births, deaths, migration, life expectancy and ages of every country since 1950 and to 2100, with the limits of the forecast and scenarios (`brz_population` → `slv_population` → `gld_population.dim_area`, `fct_area`, `fct_area_year`, `fct_age_year` and `fct_scenario_year`).
- `domains/space` (ADR-0241): every rocket launch into orbit since 1957 with its launch site, rocket and operator, and every satellite, rocket stage and piece of debris with those that are in orbit now (`brz_space` → `slv_space` → `gld_space.dim_site`, `dim_rocket`, `dim_operator`, `fct_launch`, `fct_object`, `fct_country`, `fct_country_year` and `fct_orbit_year`).
- `domains/wealth` (ADR-0244): wealth, homes, stocks, pensions and debts of US households in each quarter since 1989, by wealth, income, age, generation, education and race (`brz_wealth` → `slv_wealth` → `gld_wealth.dim_group`, `dim_item`, `fct_group`, `fct_group_quarter` and `fct_holding_quarter`).
- `domains/borders` (ADR-0247): people, cars, trucks, buses and trains that enter the USA by land from Mexico and Canada, by port of entry and month since 1996 (`brz_borders`, `slv_borders`, `gld_borders`), from the Bureau of Transportation Statistics.
- `domains/hurricanes` (ADR-0248): hurricanes and tropical storms of the Atlantic since 1851 and of the eastern and central Pacific since 1949 with their tracks, landfalls by state and country, and seasons (`brz_hurricanes`, `slv_hurricanes`, `gld_hurricanes`), from the National Hurricane Center.
- `domains/foods` (ADR-0250): nutrients, usual portions and groups of 13,600 foods (`brz_foods`, `slv_foods`, `gld_foods`), from FoodData Central of the US Department of Agriculture.
- `domains/occupations` (ADR-0253): skills, tasks, software and education of 1,000 occupations, and where AI and robots are used in them (`brz_occupations`, `slv_occupations`, `gld_occupations`), from O*NET and the Anthropic Economic Index.
- `domains/mortgages` (ADR-0257): every application for a mortgage in the United States since 2018, counted by year, state, purpose, kind of loan and home, race, ethnicity and sex, and the largest lenders (`brz_mortgages`, `slv_mortgages`, `gld_mortgages`), from the HMDA data service of the CFPB.
- `domains/vulnerabilities` (ADR-0204): publicly known security flaws and attacks (`brz_vulnerabilities` → `slv_vulnerabilities` → `gld_vulnerabilities.dim_flaw`, `dim_maker`, `dim_weakness`,
  `fct_flaw_product`, `fct_flaw_weakness`, `fct_exploited`, `fct_month`, `fct_maker_year`, `fct_weakness_year`).
- `domains/places` (ADR-0188): a profile of every US county from the Gold tables of the other domains (`gld_places.dim_county`, `dim_figure`, `fct_county_profile`, `fct_county_figure`, `fct_similar_county`).
- `domains/places` (ADR-0235): the same for every US state (`gld_state_profiles`).
- `domains/colleges` (ADR-0187): colleges of the USA since 1996, what they cost, and what graduates of each program earn (`brz_colleges` → `slv_colleges` → `gld_colleges.dim_college`, `dim_program`,
  `fct_college`, `fct_college_year`, `fct_college_program`, `fct_usa_program`, `fct_state_year`, `fct_usa_year`).
- `domains/moves` (ADR-0186): moves between US counties and states and incomes by county, from tax returns (`brz_moves` → `slv_moves` → `gld_moves.dim_county`, `fct_county_move`, `fct_state_move`,
  `fct_county_year`, `fct_state_year`, `fct_state_group_year`, `fct_county_income_year`, `fct_county_income_class`).
- `domains/air` (ADR-0184): the air quality index of each US county and day since 1980 and every measuring station (`brz_air` → `slv_air` → `gld_air.dim_station`, `dim_pollutant`, `fct_county_day`,
  `fct_station_year`, `fct_trend`, and days of good and bad air by county and state).
- `domains/roads` (ADR-0181): every deadly crash on US roads since 1975 and every vehicle recall since 1966 (`brz_roads` → `slv_roads` → `gld_roads.fct_crash`, `fct_recall`, `fct_recalled_model`, and figures
  by year, month, state, county, road user and maker). People who died are only in groups after Bronze.
- `domains/elections` (ADR-0176): money in the campaigns for Congress and President of the USA since 2008 (`brz_elections` → `slv_elections` → `gld_elections.dim_candidate`, `dim_committee`, what each campaign
  and PAC raised and spent, who paid for or against whom, and the same by race, party and month). Private donors are not loaded.
- `domains/medicare` (ADR-0175): what the health insurance of the US government spends (`brz_medicare` → `slv_medicare` → `gld_medicare.dim_drug`, spending on each drug by program, year and maker and for
  the last quarters, and people, payments, hospital use and kinds of care of the country, each state and each county).
- `domains/loans` (ADR-0172): every loan that the US Small Business Administration backed since 1991, and how it ended (`brz_loans` → `slv_loans` → `gld_loans.dim_lender`, `dim_industry`, `fct_loan`
  with one row for each loan, the same figures by year, state, industry, lender and franchise, and `fct_age` with the share that had failed 1, 2, 3 ... years after the approval).
- `domains/flights` (ADR-0171): every flight of the large US airlines, with delays, causes and cancellations (`brz_flights` → `slv_flights` → `gld_flights.dim_airport`, `dim_airline`,
  `fct_flight` with one row for each flight and one partition for each month, and the same figures by day, month, airline, airport and route).
- `domains/emissions` (ADR-0163): CO2 and greenhouse gases of every country since 1750 (`brz_emissions` → `slv_emissions` → `gld_emissions.dim_area`, `fct_area_year`). `dim_area` joins
  `gld_countries.dim_country`.
- `domains/filings` also has company profiles from the Gold tables of filings, trading and insiders (ADR-0198: `gld_companies.dim_figure`, `fct_company_profile`,
  `fct_company_figure`, `fct_similar_company`; the dimension is `gld_filings.dim_company`).
- `domains/filings` also has private offerings (ADR-0196: `brz_offerings` → `slv_offerings` → `gld_offerings.dim_issuer`, `dim_industry`, `fct_notice`, `fct_offering`,
  `fct_month` and `fct_state_month`).
- `domains/filings` also has what insiders buy and sell (ADR-0195: `brz_insiders` → `slv_insiders` → `gld_insiders.dim_company`, `dim_insider`, `dim_trade_kind`, `fct_trade`,
  `fct_company_month` and `fct_market_month`).
- `domains/filings` also has the SEC's trading activity of every US stock and fund (ADR-0154: `brz_trading` → `slv_trading` → `gld_trading.dim_security`,
  `fct_security_month` and `fct_market_day`), and what large investors hold (ADR-0155: `brz_holders` → `slv_holders` → `gld_holders.dim_manager`, `dim_security`,
  `fct_holding`, `fct_manager_quarter` and `fct_security_quarter`).
- `domains/yields` (ADR-0123, ADR-0126): daily interest rates of government bonds from the US Treasury and the ECB (`brz_yields` → `slv_yields` → `gld_yields.dim_maturity`,
  `gld_yields.fct_rate_day` and the yield curve `gld_yields.fct_curve_day`).
- `domains/agriculture` (ADR-0122): harvests, trade and stocks of farm goods from the USDA (`brz_agriculture` with every edition → `slv_agriculture` → the star
  schema `gld_agriculture.dim_country`, `gld_agriculture.dim_product` and `gld_agriculture.fct_product_country_year`, which joins to the commodity prices).
- `domains/commodities` (ADR-0121): monthly prices of raw materials from the World Bank (`brz_commodities` with every edition → `slv_commodities` → the star
  schema `gld_commodities.dim_commodity` and `gld_commodities.fct_commodity_month`, which joins to the futures markets).
- `domains/numerai` (ADR-0023, ADR-0119): Numerai Classic medallion on the tournament data that the installation downloads (`brz_numerai` → `slv_numerai`
  with quarantine → `gld_numerai.fct_tournament_features` with per-era rank features). Training and batch scoring reuse
  `train_tabular` and `batch_inference`. `numerai_submit` is refused on every path: submissions are disabled by default
  and no upload client exists in this release.

- `connections` + `routers/connections` – registry of external sources (postgres/mysql/http/s3) with
  write-only, Fernet-encrypted secrets and redaction helpers (ADR-0016).
- `landing` + `routers/files` – engineer-only uploads to `s3://<bucket>/landing/` for file ingestion.

Ingestion connectors (`packages/connectors`, ADR-0016) register `ingest_sql`, `ingest_rest` and
`ingest_file`: dlt sources extract in-process (no dlt destination/state), and Bronze writes go through
the writer catalog principal with `_source/_batch_id/_ingested_at`, additive schema evolution and
drift warnings. E2E sources are synthetic: a demo database on the platform Postgres and the
`synthetic-api` fixture (`infra/compose/docker-compose.test.yml`, test runs only).

## Additional engines (full profile, ADR-0018)
Trino 484 and Spark 4.1 work on the same Polaris tables as DuckDB and PyIceberg. Each engine has
two catalogs on the one Polaris catalog: `lakehouse` (reader principal, read-only by Polaris grants and
vended credentials) and `lakehouse_rw` (writer principal). Principals per engine
(`olh_trino_reader/writer`, `olh_spark_reader/writer`) are in the same principal roles as the
control plane's; their secrets are rendered by the API into the `trino-secrets` / `spark-secrets`
volumes at start.

| Engine | Where | Users / auth | Catalogs |
|---|---|---|---|
| DuckDB | in the API process | API RBAC | `lakehouse` (reader or writer principal per role) |
| Trino | `trino` container, HTTPS 8443 | password users `olh_ro` (analysts), `olh_rw` (engineers) via the API; file ACL | `lakehouse`, `lakehouse_rw` |
| Spark | `spark` container: Spark Connect `sc://spark:15002` (bearer token) and `./olh spark-submit` jobs | Connect token = engineer-level | `lakehouse`, `lakehouse_rw` |

The SQL service (`POST /api/sql/execute`, `engine: duckdb|trino`) applies the same rules to both
engines; engineer Trino SQL naming `lakehouse.` is routed to `lakehouse_rw`.

## Lakehouse layout
- Catalog `lakehouse` (Polaris, INTERNAL) at `s3://lakehouse/warehouse/lakehouse`.
- Namespaces by layer prefix: `brz_*` (raw, append-only), `slv_*` (validated/conformed),
  `gld_*` (curated features/marts), `plt_*` (platform), `sbx_*` (sandbox).
- Tables are Iceberg v2, Parquet/zstd, merge-on-read defaults. Naming: `dim_*`, `fct_*`, `ref_*`, `brg_*` in Gold.

### Markets medallion pipeline (reference)
Daily exchange rates of the European Central Bank (ADR-0116) → `brz_markets.ohlcv_raw` (append, ingestion metadata) →
`slv_markets.ohlcv_daily` (typed, validated, de-duplicated, loaded days are replaced,
partitioned by month; invalid rows → `slv_markets.ohlcv_rejects`; watermark in table properties) →
`gld_markets.fct_daily_features` + `gld_markets.dim_symbol` (rebuilt from Silver).

## Security model
See ADR-0014. Summary: API RBAC → per-access-level Polaris principals → vended, path-scoped,
short-lived S3 credentials → hardened DuckDB. Every denial is written to the audit log.
Interactive requests use one Polaris principal per user (ADR-0035). Restricted schemas are readable by engineers and
admins only (ADR-0086). Row filters and column masks are not supported.

## Environments
`OLH_ENVIRONMENT` (dev/test/prod) is reserved for per-environment catalogs and bucket prefixes
(M2). Today `test` only relaxes the orphan-cleanup safety floor (ADR-0021; used by `scripts/acceptance.sh`). Today isolation between environments is achieved by separate compose projects
(`OLH_PROJECT`, `OLH_NETWORK`, ports) — the restore test uses this.

## Planned additions (full profile)
Spark in notebooks and the UI (M3), GPU/CUDA training images (M4), Keycloak (M6), Prometheus/OTel/Grafana (M6),
Ollama + MCP server (M7), event sensors (M2, ADR-0017). Dagster, Marquez, Trino, Spark and MLflow are in place (above).
See ROADMAP.md.
