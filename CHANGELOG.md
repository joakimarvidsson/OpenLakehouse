# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and versions follow [Semantic Versioning](https://semver.org/). From 1.0, breaking changes to the API,
configuration or data layout need a major version; upgrade notes say how.

A release is cut by adding a `## [X.Y.Z] - YYYY-MM-DD` section, setting every version string to `X.Y.Z`
(`scripts/release_check.py` lists them) and pushing the tag `vX.Y.Z`. See [docs/releasing.md](docs/releasing.md).

## [Unreleased]

## [1.91.0] - 2027-01-02

### Added
- Planets around other stars: the pipeline `exoplanets_medallion` loads every confirmed planet from the NASA Exoplanet Archive into `gld_space.fct_exoplanet`, `fct_exoplanets_year` and `fct_exoplanet_finder`, with its star, when and how it was found, a size class, whether it gets about as much light as Earth, and its distance from us. Dashboard template **Planets around other stars** (ADR-0262). New setting `OLH_EXOPLANETS_URL` for closed networks.
- When the assistant needs two seconds or more to find the tables for a question, the log of the API says how long each step took.

## [1.90.0] - 2027-01-02

### Fixed
- The first SQL suggestion after ten quiet minutes could take several seconds in a lakehouse with hundreds of tables: the assistant read the tables of its answer one after the other, behind the tables that it reads ahead for the next question. It reads them at once now, and the reading ahead waits (ADR-0261).

## [1.89.0] - 2026-12-28

### Added
- Stress in financial markets (ADR-0259): the pipeline `market_stress_medallion` loads the Financial Stress Index of the US Office of Financial Research, one number for each trading day since 2000 with its five causes and three regions, into `gld_funding.fct_market_stress_day` and `fct_market_stress_year`. Dashboard template "Stress in financial markets". Setting `OLH_MARKET_STRESS_URL` for a mirror.

### Security
- PyArrow 26.0.1 in the API, notebook and MLflow images, for GHSA-9v8h-qqgm-4m35 (critical).

### Fixed
- The table search (`/api/catalog/semantic-search`, `find_tables`) kept the scores of tables that it moved up for their layer, so the list was no longer in the order of its scores. A table that moves now takes the score of its place.
- The check for sums of twelve-month totals did not see a column that the query wrote in other letter case.
- `vulnerabilities_medallion` failed in the first days of a year when the NVD had no file for it yet, and `moves_medallion` failed from 1 January 2027 on, because the IRS has the moves of 2024 and not yet the incomes by county. Both now load what is there and record a failed warning check; a hole between two years still stops the run (ADR-0260).

## [1.88.0] - 2026-12-28

### Added
- Online feature store (ADR-0258): the pipeline `publish_features` keeps the newest available values of each entity of a feature view in the control-plane database, `POST /api/features/online` reads them in milliseconds, and `POST /api/ml/models/<name>/predict` answers from them with `"lookup": {"entities": [...], "online": true}`. Buttons on the Features page.

### Changed
- When an answer of the assistant stays with an old year although it was asked to look again, a note under it gives the newest rows.

### Upgrade notes
- One database migration adds a table and three empty columns. Going back to 1.87.0 needs `alembic downgrade d4f6a8c0e2b1`, which drops the copy and nothing else.

## [1.87.0] - 2026-12-28

### Added
- US mortgages (ADR-0257): every application since 2018, by year, state, purpose, kind of loan and home, race, ethnicity and sex, how often lenders say no, and the 100 largest lenders of each year, from the HMDA data of the Consumer Financial Protection Bureau. Pipeline `mortgages_medallion`, dashboard template **US mortgages**, setting `OLH_MORTGAGES_URL`.

### Changed
- The search for tables, which the assistant and MCP clients use, puts the finished Gold table of a source before its Silver and Bronze tables, unless the question asks for raw rows.

### Fixed
- The assistant no longer adds up columns that hold a total of twelve months in each row, such as `customs_paid_out_12m_usd`. Asked about tariff refunds, it gave nine trillion dollars beside the right 21 billion.

## [1.86.0] - 2026-12-28

### Added
- [docs/data.md](docs/data.md) lists all real data that an installation can load, with its source, dashboard and a question that it answers (ADR-0254). It is written from the pipelines, and a test keeps it up to date.

### Changed
- A new README with pictures of real dashboards. The old one still called the project pre-1.0.
- `gld_government_cash.fct_day` has what the US customs agency pays out beside the tariffs taken in: `customs_paid_out_usd` and its twelve months. Asked how much was paid back in tariffs, the assistant had added up the tariffs taken in. The columns are filled with the next day of the statement.
- When the assistant writes a plus before a number that is below zero in its result, it is sent back once with the right value. It also reads results with 4 decimals at most, which takes a small model less time (ADR-0256).
- The second answer of the assistant, after OpenLakehouse sent the first one back, no longer starts with an excuse for an answer that nobody saw (ADR-0252).

### Fixed
- **What the assistant sends (ADR-0255).** The Assistant page said that table rows are never sent to the model. That was only true for the two helpers in the SQL editor: the assistant reads the results of its own queries, so the server at `OLH_ASSISTANT_URL` receives them. The page now says so, and names the model and the server. If `OLH_ASSISTANT_URL` points to a hosted service, check that you want this.
- With cloud fallbacks turned on, an earlier answer that rests on table rows could go to them with the next question of the same conversation. It now stays with the local model, unless `OLH_ASSISTANT_CLOUD_ROWS=true`. `GET /api/assistant/status` has a new field, `agent_sends`.
- Versions 1.84.0 and 1.85.0 had their heading twice in this file.

## [1.85.0] - 2026-12-28

### Added
- Occupations and AI (ADR-0253): 1,016 occupations with 18,800 tasks, their skills, software, education, neighbours and 54,000 job titles from O*NET, and where people use AI and what robots can do in each, from the Anthropic Economic Index. Pipeline `occupations_medallion`, dashboard template **Occupations and AI**, settings `OLH_OCCUPATIONS_URL` and `OLH_OCCUPATIONS_AI_URL` for mirrors.

### Fixed
- The image of the API copies all datasets in one step. With one step for each it had more layers than Docker allows.

## [1.84.0] - 2026-12-28

### Added
- Daily money of the US government (ADR-0251): what it took in and paid out on each working day since October 2005, until yesterday: taxes, tariffs and tariffs paid back, Social Security, Medicare, defense, interest, and 700 lines such as NASA. By day, month and financial year, against the same days of the year before. Pipeline `government_cash_medallion`, dashboard template **Daily money of the US government**.

### Changed
- When the answer of the assistant leaves out the newest years of its own result, it is sent back once with the newest row (ADR-0252).

## [1.83.0] - 2026-12-28

### Added
- What is in food (ADR-0250): 43 nutrients of 13,600 foods and dishes, from the US Department of Agriculture: in 100 g, in a usual portion and as part of the need of a day, what a cup or a slice weighs, and groups of foods compared. Pipeline `foods_medallion`, dashboard template **What is in food**, setting `OLH_FOODS_URL` for a mirror.

## [1.82.0] - 2026-12-28

### Added
- Hurricanes (ADR-0248): every hurricane and tropical storm of the Atlantic since 1851 and of the eastern and central Pacific since 1949, with this season: strength, track, where it came ashore by state and country, how often each state is hit, and seasons against the normal. Pipeline `hurricanes_medallion`, dashboard template **Hurricanes**, settings `OLH_HURRICANES_URL` and `OLH_HURRICANES_RECENT_URL` for a mirror.

### Changed
- When the assistant only says what it would query next, it is sent back to do it (ADR-0249).

## [1.81.0] - 2026-12-28

### Added
- Who enters the USA by land (ADR-0247): people, pedestrians, cars, trucks, buses and trains from Mexico and Canada at each border crossing in each month since 1996, with the crossings on the map, their rank and the change. Pipeline `borders_medallion`, dashboard template **Who enters the USA by land**, setting `OLH_BORDERS_URL` for a mirror.

## [1.80.0] - 2026-12-28

### Added
- Who owns the wealth of the USA (ADR-0244): wealth, homes, stocks, pensions and debts of US households in each quarter since 1989, by wealth (top 0.1%, top 1%, bottom 50%), income, age, generation, education and race, and how rich one must be to belong to the top. Pipeline `wealth_medallion`, dashboard template **Who owns the wealth of the USA**, setting `OLH_WEALTH_URL` for a mirror.

### Changed
- When a query of the assistant asks for a year or another number that no row has, the assistant hears which there are, with the corrected query. When the question is about those that lose the most and the rows are those that gain, it hears that too (ADR-0245).
- When the assistant drafts the same dashboard, notebook, SQL model or metric again in one answer, you see only the last draft (ADR-0246).
- The assistant also proposes to load missing data when the model looked at the list of pipelines first (ADR-0246).
- Filler words such as "none" in a metric that the assistant proposes mean that the field is empty (ADR-0246).

## [1.79.0] - 2026-12-28

### Added
- Six new figures in the country profiles (ADR-0243): median age, people of 65 or more, migration, the change in the number of people until 2050, working satellites, and rocket launches. Run `population_medallion` and `space_medallion` for them.

### Changed
- `standing` in all profiles says how many have the same value, such as "lowest of 217, with 131 equal".

## [1.78.0] - 2026-12-28

### Added
- Rockets, satellites and space debris (ADR-0241): every launch of a rocket into orbit since Sputnik in 1957 with its launch site on the map, rocket, operator and result, and every satellite, rocket stage and piece of debris ever catalogued, with those that are in orbit now. Pipeline `space_medallion` with a location dimension of launch sites, one row for each country, and a dashboard template. The source is GCAT by J. McDowell (CC BY 4.0), without a key. Set `OLH_SPACE_URL` for a mirror.

### Changed
- When no name contains the text that you search for, the catalog search of the assistant and of connected apps (`search_catalog`) says which tables are about it (ADR-0242).

## [1.77.0] - 2026-12-28

### Added
- Population of the world to 2100 (ADR-0240): people, births, deaths, migration, life expectancy and ages of 237 countries and areas since 1950, the forecast of the United Nations with its limits, five scenarios, and one row for each country with the year in which it has the most people. Pipeline `population_medallion`, dashboard template **Population of the world to 2100**. CC BY 3.0 IGO, no key.

### Changed
- Before the assistant says that there is no data, it reads the tables that fit the question best (ADR-0239).
- `standing` in the profiles says "best" or "worst" where one end is better, such as "worst of 51", and "highest" or "lowest" elsewhere.

## [1.76.0] - 2026-12-28

### Added
- How the planet changes (ADR-0238): temperature of the planet, its halves and belts since 1850, CO2, methane and nitrous oxide in the air, sea ice and sea level, against 1850 to 1900. Pipeline `planet_medallion`, dashboard template **How the planet changes**. From NOAA and the National Snow and Ice Data Center: free to use, no key.
- The profiles of US states, counties, countries and companies say for each figure how good a place is: `best_rank`, `worst_rank` and `standing` in words, beside its title and unit. The assistant no longer takes the state with the most uninsured people for the best one.

## [1.75.0] - 2026-12-28

### Added
- US state profiles (ADR-0235): 34 figures of ten pipelines for each state in one row, from incomes, rent and jobs to health, homicides, road deaths and climate, with the rank of each state and the states most like it. Pipeline `state_profiles`, dashboard template **US state profiles**. It loads nothing new.

### Changed
- The assistant takes the newest whole year of a table when a question names none, and looks up both lists when a question asks for the first in two things (ADR-0236).
- Asked for three bachelor's degrees, the assistant no longer answers with the two levels bachelor and master (ADR-0237).

## [1.74.0] - 2026-12-28

### Changed
- When you ask the assistant two things at once and it answers one and offers to look at the other, it now does so by itself (ADR-0233).
- A count by the assistant no longer leaves out the rows that only a metric leaves out, and answers have names such as Microsoft where a table has them beside the key (ADR-0234).

## [1.73.0] - 2026-12-28

### Added
- How Americans live (ADR-0232): rent, household income, poverty, unemployment, home values, the way to work, schooling, health insurance and birthplace, for the country, each state, 650 cities and 520 metro areas in each year from 2021 to 2025, and for all 3,144 counties. Pipeline `households_medallion`, dashboard template **How Americans live**. From the American Community Survey of the US Census Bureau: public domain, no key.

## [1.72.0] - 2026-12-28

### Added
- The assistant and connected apps are told when a sum counts the same row many times, because a join repeats it, such as the road deaths of a state for each of its counties (ADR-0231). The joined table itself is asked, so it works for your own tables too.
- Road deaths for each 100,000 people, by state and for the whole country since 1975, in `gld_roads.fct_state_year` and `gld_roads.fct_year`, with a map and a chart in the dashboard template **Road deaths and recalls**. They need `us_counties_medallion` to have run. `fct_state_year` has the name of the state too.

## [1.71.0] - 2026-12-28

### Changed
- The search for tables counts shared words as well as meaning (ADR-0229). On 496 real tables and 48 questions, the right table comes first 39 times instead of 36, and for 37 questions in everyday words 25 times instead of 20.

### Fixed
- Without an embedding model, as with some cloud services, the assistant's search for tables failed. It now searches by words. `/api/catalog/semantic-search` no longer answers 503 then.
- When a local model stopped in the middle of an answer, for example because memory ran out, the whole answer was lost. It is now asked once more, and the message says what to do when that fails too (ADR-0230).

## [1.70.0] - 2026-12-27

### Added
- What medicines cost US pharmacies (ADR-0228): the price of 10,700 medicines in each month since November 2013, how it changed in one and five years, and what a brand costs against its generic, with the name of the generic. Pipeline `medicines_medallion`, dashboard template **Prices of medicines in US pharmacies**. Public domain, no key.
- How much each national football team became stronger or weaker within a year, in `gld_football.dim_team` and on the dashboard.

## [1.69.0] - 2026-12-27

### Fixed
- "How many orders did we get?" could be answered with an amount of money, from a metric. The model is now told that a metric in euros or percent does not say how many (ADR-0226).
- The last step of a long answer made a local model read the whole conversation again, for up to 15 minutes without a graphics card. It now reads only what is new (ADR-0227).

## [1.68.0] - 2026-12-27

### Fixed
- The assistant could say that it has no data about something without a look at the tables, for example about football. It now searches them first (ADR-0222).
- When a filter found nothing, the assistant could be sent to a similar value in the wrong column. The column that has the whole value now comes first (ADR-0223).
- A local model could promise a proposal and not make it, use `distance_km` as if it were a column, or count "the last 12 months" from a day that it made up. It is now told how to do each of them right (ADR-0224).
- A count that a model took for a yes or no, such as `exploited = 1`, gave no rows or the wrong ones. The model is now told that the column is a count and how to use it (ADR-0225).

## [1.67.0] - 2026-12-27

### Changed
- A local model reads about 40% fewer instructions before it answers a question (ADR-0219): the tools for drafting dashboards, notebooks, SQL models, tests, descriptions and schedules come only when something is to be made or changed, or when the model asks for them. Without a graphics card that saves minutes after each start of the model.

### Fixed
- "Where do most refugees come from?" no longer brings the tool for the lineage of columns, which made a local model read all instructions again (ADR-0219).
- The assistant could give the change from 2023 to 2024 as the one from 2024 to 2025. It is now told between which years a change lies when it reads the rows of an older year (ADR-0220).
- The assistant could answer from a result that it had been told not to use, such as refugees added up over all years. Population, employees, deposits and the like are now recognized as figures that must not be added up over years in any table. It also notices when a query takes a number for the name of a country or the like. The corrected query now runs when a model repeats a wrong one, and an answer that still rests on such a result has a note that says why (ADR-0221).

## [1.66.0] - 2026-12-27

### Fixed
- The first question to the assistant after a restart does not wait until the descriptions of all tables are read by the embedding model, which took up to 18 minutes without a graphics card (ADR-0218). They are kept in the control database, and new ones are read in the background. Until then, new tables are found by their words. One migration adds a table.

## [1.65.0] - 2026-12-27

### Added
- **Refugees and asylum** (ADR-0217): who fled from which country to which since 1951, who is displaced inside a country, who went home, and how requests for asylum were decided, from the UN Refugee Agency. The newest figures are those of June, and are marked as half a year. With a dashboard. Run the pipeline `refugees_medallion`.
- The country profiles know two figures more: people who fled from the country, and people it hosts, for each 1,000 inhabitants.
- The assistant is told when it adds up people over years who are counted again each year.

## [1.64.0] - 2026-12-27

### Added
- **War and organized violence** (ADR-0215): every known event since 1989 with day, place, parties and an estimate of the people killed, from the Uppsala Conflict Data Program, up to last month. Each event has the country of today, so Gaza and South Sudan stand for themselves. Events of this year are marked as preliminary. With totals by country, year and parties, and a dashboard with a map of the places. Run the pipeline `conflicts_medallion`.
- The country profiles know two figures more: people killed in war and organized violence for each 100,000, and the strength of the national football team.
- The assistant is told when its query ranks by a change in percent although the question asks who has the most (ADR-0216).

### Changed
- The full test in CI does not repeat the unit tests that the job before it has passed on the same commit. It is 10 to 20 minutes shorter.

## [1.63.0] - 2026-12-27

### Added
- **International football** (ADR-0213): every match of men's national teams since 1872 with goals and penalty shootouts, how strong each team is, the record of each two teams, and a forecast of each match that only knows the matches before it. The dashboard shows how often the forecasts were right. Run the pipeline `football_medallion`.

### Fixed
- Better descriptions of tables and columns in a new version now reach tables that are there already, with the next run of the pipeline (ADR-0214). Before, they were written only with a new table, so the assistant kept reading the old text. What a person has written stays.

### Changed
- Unit tests run side by side.

## [1.62.0] - 2026-12-27

### Added
- **Every nonprofit of the USA** (ADR-0212), from the list of the tax authority: two million charities, churches, foundations, universities, hospitals, unions and clubs with their field, revenue and assets, and totals by state and field. With a dashboard. Run the pipeline `nonprofits_medallion`. Names of contact persons and streets are never stored.

### Changed
- The columns on changes in new homes and employees now say that a change is large where the numbers are small. A small model had ranked the counties with the most new homes by the change.

## [1.61.0] - 2026-12-27

### Added
- **New homes in every US county** (ADR-0211), from the building permits of the Census Bureau: houses and apartments in each county since 1990 and each state since 1980, what they cost to build, and this year so far against the same months of the year before. With a dashboard. Run the pipeline `homes_medallion`. The county profiles have the new homes of five years for 1,000 people.

### Fixed
- When loaded data has a column under another name than the table, such as `JOBS` for `jobs`, the load stops and says which. Before, the column was stored as empty without a word.
- The county profiles say what a mild summer and a mild winter are, because a small model took 37 degrees for mild.

## [1.60.0] - 2026-12-27

### Added
- **Businesses, jobs and wages by industry in every US county since 2012** (ADR-0210), from the Census Bureau: how many people work in each industry, what they earn, how it changed, and what a county is known for against the country. With
  a dashboard. Run the pipeline `businesses_medallion`. The county profiles have the pay of a job and the change of jobs in five years.

## [1.59.0] - 2026-12-27

### Added
- **The climate in the county profiles** (ADR-0209): highest temperature in July, lowest in January, and rain, each as the mean of ten years. The counties most like San Francisco are now its neighbours. Run `climate_medallion`, then
  `county_profiles`.

- Maps have a setting for the value where the two colours meet, such as 100 for "% of normal". Rain below normal is now red on the climate dashboard, and scores below the middle are red.

### Fixed
- A year as the big number of a dashboard reads 2024 and not 2,024. Text stays as the query wrote it.

## [1.58.0] - 2026-12-27

### Fixed
- **Figures are added up and not counted** (ADR-0208). A small model wrote `COUNT` over a column that has a number of things in each row, so everybody got 1. The assistant now notices that and gets the right query. One more evaluation
  case, 67 in all.

## [1.57.0] - 2026-12-27

### Added
- **US climate since 1895** (ADR-0207): temperature, rain and drought of all 3,142 counties and 50 states in every month, 5 million rows from NOAA, against the mean of 1991 to 2020. With the rank of each year, how fast each county
  gets warmer, and its records. Pipeline `climate_medallion`, dashboard template **US climate since 1895**. Free and without a key.

## [1.56.0] - 2026-12-27

### Changed
- **Faster with hundreds of tables** (ADR-0206). The start page, the search and the table list of the SQL editor read only tables that changed since the last time. With 430 tables that takes 0.8 seconds instead of 2 to 6. Each table is
  still asked for with the rights of the person who looks.

## [1.55.0] - 2026-12-27

### Fixed
- **The last year is counted from the end of the data** (ADR-0205). Where a source ends months ago, the assistant's "last year" had only the months until then, and its sums were too low. It now gets the corrected query, and is told
  to say when the data ends.

## [1.54.0] - 2026-12-27

### Added
- **Security flaws and attacks** (ADR-0204): all 434,773 publicly known flaws of software and devices since 1988, with severity, maker, product and kind of mistake, the 1,867 that are used in attacks, those used by ransomware, and
  how likely an attack is in the next 30 days. Pipeline `vulnerabilities_medallion`, dashboard template **Security flaws and attacks**. Free and without a key.
- **Answers to scheduled questions are told outside the platform**, where their owner ticks that (ADR-0202). The message has a link, without the question or the answer. An admin picks the event for a destination.

## [1.53.0] - 2026-12-27

### Added
- **A profile of every country** (ADR-0203): people, economy, spending, debts, interest rates, electricity, CO2 and AI models of 217 countries in one row each, from the Gold tables of seven pipelines, with ranks, the value five
  years before and the countries most like each one. Pipeline `country_profiles` and the dashboard template **Country profiles**.

## [1.52.0] - 2026-12-27

### Added
- **People outside the platform are told when something fails** (ADR-0202). An admin adds a Slack or Mattermost channel, an ntfy topic, e-mail addresses or a webhook under Settings, Notifications. A scheduled run that failed
  for good, or an alert whose owner allows it, then sends a message with a link. It never holds data or error texts.

## [1.51.0] - 2026-12-27

### Added
- **The assistant gets the whole corrected query** (ADR-0201). When its query leaves out the period or the kind of rows that the question names, or ranks a list of names it chose, the note has the finished query, because
  small models sent the same query again when they were told only which condition to add.

### Fixed
- The first question after a start no longer waits until the columns of several hundred tables are read. They are read ahead in the background, after a
  start and after each run that brings new tables, and a question waits 1.5 seconds for them at most.

## [1.50.0] - 2026-12-27

### Added
- **Follow the changes of a PostgreSQL table** (ADR-0200). The new pipeline `ingest_changes` copies a table once, and then brings in only the rows that were added, changed or deleted since, from the database's own log.
  Nothing has to be installed. The form on the page Connections has a box for it, and a run that lacks something says which command the owner of the database has to run.

## [1.49.0] - 2026-12-27

### Added
- **The assistant keeps kinds of rows apart** (ADR-0199). When its query adds up or ranks rows of kinds that must stay apart, such as companies and the funds that invest in them, it is told so, with the condition to add.
  It is also told when it ranks only a few states, companies or countries that the question does not name.

### Fixed
- The names of companies and insiders are the same in every run on the same data, also when several reports came on the same day.

## [1.48.0] - 2026-12-27

### Added
- **US company profiles** (ADR-0198). A new pipeline puts what three others know about each US listed company in one row: size, growth, profit, debts, research, payments to owners, trading, trades of insiders and bad news.
  It says how each company ranks among all and in its industry, and which ten companies are most like it. It loads nothing itself and leaves out what has not been loaded. With a dashboard and a project template.

### Fixed
- Company filings: profit and equity are there for more companies, because those that report them only together with the other owners of their subsidiaries count, too. The link of a year or quarter goes to the filing that
  most of its figures are from. Before, it could go to another one, and change from run to run.
- The full test of the joins now also covers the tables of large investors, trading, insiders, private offerings and the profiles of counties and companies.

## [1.47.0] - 2026-12-27

### Added
- **Who raises private money** (ADR-0196). The new pipeline loads the notices of startups, funds, real estate and other companies that raise money in the USA without a public offering, since
  2008, about 16,000 each quarter. It finds the new money in each notice, tells new offerings from what older ones add, keeps funds apart from companies, and adds up months by industry and state. The people named are never stored. With
  a dashboard and a project template. It needs `OLH_SEC_CONTACT`.

### Changed
- Pull requests ask only the public sources whose own code changed, not all of them for a new version number (ADR-0197). Every week all are asked, as before.

## [1.46.0] - 2026-12-27

### Added
- **What insiders buy and sell** (ADR-0195). The new pipeline loads the trades of directors, officers and large owners of US companies with shares of their own company since 2006, from
  their reports to the SEC. It tells purchases and sales at the market from pay, tax and gifts, applies corrections, leaves out doubtful prices and repeated reports, and never stores where
  people live. With a dashboard and a project template. It needs `OLH_SEC_CONTACT`.

## [1.45.0] - 2026-12-27

### Added
- **AI models, chips and data centers** (ADR-0194). The new pipeline loads 3,900 AI models with maker, size and whether anybody can download them, how able language models are and how far open ones are behind, scores in 14 tests,
  what training took, chips by quarter, the largest data centers and supercomputers with their place, and what is reported about the companies, from Epoch AI. With a dashboard and a project template. No key.
  New address: `epoch.ai`.
- **What large investors hold** (ADR-0155). The new pipeline **Fund holdings** loads what funds, banks and other large investors report to the SEC each quarter: every holding, what they
  bought and sold, and who holds a company. Gold has a location dimension of investors with city, state and country. Amendments count, and reports in the wrong unit are corrected.
- **How US stocks are traded** (ADR-0154). The new pipeline **US stock trading activity** loads shares traded, trades, cancelled and hidden orders of every US stock and exchange-traded
  fund since 2012 from the SEC. Both have a dashboard and a project template, need `OLH_SEC_CONTACT` ([how](docs/operations.md)), and access to `www.sec.gov`.

### Fixed
- The assistant no longer looks for tables called "rows" or "counts" when a question says "count the rows of".

## [1.44.0] - 2026-12-27

### Added
- **Rules and executive orders of the US government** (ADR-0193). The new pipeline loads every rule and proposed rule since 2015 with its agency, summary and dates, and every executive order, proclamation and other document
  of a president since 1994, from the Federal Register. With a dashboard and a project template. No key. New address: `www.federalregister.gov`.
- **The assistant notices rows that do not say what they are about** (ADR-0190). A small model that was asked for the best paid degrees got "bachelor" three times and stopped. It is now told which columns tell the
  rows apart. New evaluation case: `best_degrees`.
- **The assistant gets the names of the codes in a result** (ADR-0191): `14.09 = Computer Engineering`, from the dimension that the table declares. Works for all sources, with the rights of the user.
- **Maps of the counties of the USA** (ADR-0192), for dashboards and for the assistant. The dashboards of county profiles and health show every county instead of circles for the largest. Among many places, a few extremes no longer take all colours.

## [1.43.0] - 2026-12-27

### Added
- **Health in the USA** (ADR-0189). The new pipeline loads 40 health measures of every county, such as diabetes, obesity, smoking and health insurance, what people die of by age, sex and state, and deaths from drug
  overdoses by month, drug, state and county. With a dashboard and a project template. No key. New address: `data.cdc.gov`.
- **US county profiles** (ADR-0188). A new pipeline puts what eight others know about each US county in one row: people, income, output, house prices, moves, air, road deaths, storm damage, health and what care costs. It says how each
  county ranks in the country and which ten counties are most like it. It loads nothing itself and leaves out what has not been loaded. With a dashboard and a project template.

### Security
- When a required setting was missing or wrong at the start, the message in the log also printed the values of other
  settings, which can be passwords, keys and the contact for the SEC. Messages now name the setting only. If a start
  failed that way before, look through the logs that you keep or share, and change what they show.

## [1.42.0] - 2026-12-27

### Added
- **Colleges in the USA** (ADR-0187). The new pipeline loads every college, university and career school since 1996 with its place, students, admission, tuition, price after grants, completion, debt and earnings, and what
  graduates of 420 programs owe and earn, at each college and in the whole country. With a dashboard and a project template. No key. New addresses: `collegescorecard.ed.gov` and
  `ed-public-download.scorecard.network`.
- **Moves and incomes in the USA** (ADR-0186). The new pipeline loads how many people moved from each county and state to each other one, year by year since 2012, with the income they took along and their
  age and income groups, and what people in each county earn from wages, business and investments, all from tax returns. With a dashboard and a project template. No key. New address: `www.irs.gov`.
- **Tables join by distance** (ADR-0185). `distance_km(latitude, longitude, latitude, longitude)` works in every query, SQL model and dashboard, on DuckDB and Trino, and the assistant knows which tables have
  places. So it can say which air quality station is closest to an airport, or how many deadly crashes happened near one.
- **Air quality in the USA** (ADR-0184). The new pipeline loads the air quality index of each county on each day since 1980, 12 million, ozone, particles, NO2, SO2, CO and lead at each station and year
  against the limits, and the place of all 21,000 measuring stations as a location table. How the air changed is told at the same stations in all years. With a dashboard and a project template. No key.
  New address: `aqs.epa.gov`.

### Fixed
- The first question to the assistant took longer with every table, up to several seconds with 400 of them, because it
  read the columns of all tables each time. It now remembers the columns of tables that were opened in the last ten
  minutes to find the right ones, and still reads the columns of those it uses.
- A widget added to a dashboard while a refresh was running stayed at "Not refreshed yet". A new widget now computes
  itself.

## [1.41.0] - 2026-12-27

### Added
- **Get all tables back when the catalog is lost** (ADR-0182). `openlakehouse-api rebuild-catalog` finds the tables in the object storage that the catalog does not have and registers them again, with all rows and their
  history. It lists them first and changes nothing without `--apply`. Until now a damaged catalog meant going back to the last backup. The steps are in `docs/runbook.md`.
- **Models that choose one of several labels** (ADR-0183). `train_tabular` takes a text column as the target now, such as the component of a recall, and gives the most likely label with the chance of each. All seven
  families can do it, and `model_family=best` compares them. The result stands next to always naming the most common label. Scoring, serving, `check_model`, asking a model and the proposals of the assistant know labels as well.

### Changed
- A schema that lost its comment gets it back with the next run of its pipeline.

### Fixed
- **US flights load again.** The Bureau of Transportation Statistics took its list of airline names down on 2026-12-27, and the pipeline stopped there. It keeps the last names now, warns, and loads the flights.

## [1.40.0] - 2026-12-27

### Added
- **Road deaths and vehicle recalls in the USA** (ADR-0181). The new pipeline loads every deadly crash since 1975, 1.9 million, with place, hour, light, weather, alcohol and speed, and every recall of a vehicle,
  tire or child seat since 1966 with its models and defect. Codes that changed over 50 years have one meaning. With figures by year, month, state, county, road user, age and maker, a dashboard and a project
  template. No key. New address: `static.nhtsa.gov`.
- **Home says when a model became worse.** A model in use that does worse on new rows, or that a newer version beats, stands among the alerts on Home with what to do, after `check_model` has looked at it (ADR-0179).

### Changed
- Home and the SQL editor open twice as fast when there are many tables: Home with 285 of them in two seconds instead of four.
- The assistant takes "can we use machine learning to ..." and "I want a classifier for ..." as a request, and proposes the training instead of only describing it.

## [1.39.0] - 2026-12-27

### Added
- **Let the platform pick the kind of model** (ADR-0178). With `model_family=best`, `train_tabular` tries all seven families on the earlier training rows, measures them on the later ones and trains the best. The run
  says how each did, and warns when none beats always giving the average. The assistant proposes this now. The Models page shows what was compared.
- **Know when a model needs training again** (ADR-0179). The new pipeline `check_model` measures a model on rows that are newer than all it has seen, says which inputs have moved, also before the answers are
  known, and whether the newest trained version does better on the same rows. It writes `gld_ml.model_checks`, and the Models page shows the result. It never trains or promotes by itself.
- **Ask a trained model about one case** (ADR-0180), in your own words: "how likely is a loan of $50,000 in Texas to fail?". Say what you know. The rest is averaged over real rows, and the answer comes with what is usual,
  what each thing you said changed, and how good the model is. The assistant and connected AI tools can do it, and the Models page has a form for it.

### Fixed
- A run that failed before its first step, for example because the catalog refused the platform, stayed "running" until the next restart, and was not tried again. It is recorded as failed now, with the reason.

## [1.38.0] - 2026-12-27

### Added
- **The money in US elections** (ADR-0176). The new pipeline loads what every campaign for Congress and President raised and spent since 2008, what PACs, super PACs and parties have, and which of them paid
  for or against which candidate, with totals by race, party and month. Made-up filings, some of billions of dollars, are marked and not counted, and a campaign with two ids, such as Biden and Harris in
  2024, counts once. Private donors are not loaded. With a dashboard and a project template. No key. New addresses: `www.fec.gov` and the storage it forwards to (`*.s3-us-gov-west-1.amazonaws.com`).

- **An open foundation model for tables** (ADR-0177). `train_tabular` has a new model family, `tabicl`: it was trained on millions of tables before, reads up to 50,000 of your rows and answers, without training
  or settings. On four real yes/no questions with 500 or 2,000 rows its probabilities were better than the best of four other families in seven of eight cases. With many rows LightGBM is still better, and stays the
  default. The weights are open (BSD-3-Clause) and fetched from `huggingface.co` when first used, or from a mirror.

## [1.37.0] - 2026-12-27

### Added
- **Models that answer yes or no** (ADR-0173), such as "will this loan fail?". When the target of `train_tabular` is a yes/no column, the model gives a probability, with measures that fit. Text columns can be used,
  and `where` picks the rows. Every run says which columns the result rests on, and warns when one column gives the answer away because it is filled in afterwards. The Models page shows it.
- **Ask the assistant for a model** (ADR-0174): "train a model that predicts which loans will fail". It looks at the data, picks the columns to learn from, leaves out those that tell the answer and says which. You start the run.
- **What Medicare and Medicaid spend** (ADR-0175). The new pipeline loads the spending of the health insurance of the US government on 5,700 drugs, by program, year and maker, with the newest quarters, and
  what the care of people costs in each state and county since 2014: by kind of care, with hospital stays, readmissions and visits to emergency rooms. With a dashboard and a project template. No key. One new
  address: `data.cms.gov`.

### Changed
- `train_tabular` and `batch_inference` read only the columns that they need, not the whole table.

## [1.36.0] - 2026-12-27

### Added
- **Two million loans to small businesses, and how they ended** (ADR-0172). The new pipeline loads every loan that the US Small Business Administration backed since 1991: amount, interest rate, industry,
  state, lender, franchise, and whether it was paid back or failed. With the same figures by year, state, industry, lender and franchise, a table that compares old and new years at the same age, a
  dashboard and a project template. Names and addresses of borrowers are not stored. No key. One new address: `data.sba.gov`.
- **Every flight inside the USA** (ADR-0171). The new pipeline loads each flight of the large airlines since 1987, as many months as you want, half a million flights a month: how late it was and why, or
  why it was cancelled. From the US Bureau of Transportation Statistics, without a key. With airports and their coordinates as location dimension, airlines, figures by day, month, airline, airport and
  route, a dashboard and a project template. Two new addresses: `transtats.bts.gov` and `davidmegginson.github.io` (the list of airports of OurAirports).

## [1.35.0] - 2026-12-27

### Added
- **What households, companies and governments owe** (ADR-0168). The new pipeline loads the debt of 43 countries, the euro area and four other groups by quarter, as % of GDP and in dollars, what
  households and companies pay for it, and the credit gap that warns of banking crises. From the Bank for International Settlements, without a key and without a new address: it uses `data.bis.org`, like
  the central banks. With a location dimension, a dashboard and a project template.
- **The assistant's sums are checked** (ADR-0169). Language models do sums by feel: one gave two years to the cent and was 50 million dollars off with the difference. Differences, sums, ratios and
  percentages in an answer are now worked out again from the exact values. A wrong one is corrected before you see it, and a right one no longer gets a warning or costs another step.
- **No alerts in the wrong direction** (ADR-0170). When you ask to be told of a fall and the model drafts an alert for a rise, which would never come, it has to correct that first.

## [1.34.0] - 2026-12-27

### Added
- **What the US government gives** (ADR-0166). The new pipeline loads the grants to states, cities, universities and others by agency, programme, recipient, month and place, from USAspending.gov. Medicaid
  is more than half of all grants and hides the rest, so every state also has its sum without it, and for each person. With a location dimension, a dashboard and a project template. Without a key and
  without a new address: it uses `api.usaspending.gov`, like the contracts.
- **The assistant notices periods that are not published in whole** (ADR-0167). Asked how grants changed in the newest year, it no longer reports a fall of 75% because the largest agency has not
  published yet: it leaves the year out or says so. This works for every table with a column `is_complete`.

### Fixed
- A fiscal year of contracts counts as complete only when every large agency has published it.
- The contracts of the US government load in October too. The source gives twelve months of zero for a fiscal year that has just begun, and the run stopped there.

## [1.33.0] - 2026-12-26

### Added
- **What comes next, for any query** (ADR-0165). A result with dates and numbers in the SQL editor has the button **What comes next?**: a chart and a table with the forecast, the range, and how far off
  such forecasts were on the recent past. The assistant and connected apps have it as the tool `forecast_series`, so "What will inflation in Norway be in February?" works without a metric.
- **What the currencies of the world are worth** (ADR-0164). The new pipeline loads what a US dollar costs in 147 currencies, by month, and how the money of 63 countries does against that of all their
  trading partners, also after inflation, so that you see which are cheap or expensive for their own history. From the Bank for International Settlements, without a key and without a new address: it
  uses `data.bis.org`, like the central banks. With a dashboard and a project template.
- **CO2 and greenhouse gases of every country since 1750** (ADR-0163). The new pipeline loads the Global Carbon Budget: emissions by fuel, per person and as a share of the world, what people consume
  with imports, methane, land use and the warming that each country caused. With a location dimension of countries, the EU, the world, ships and planes that joins the countries. Without a key. With a
  dashboard and a project template. It needs access to `owid-public.owid.io`.

## [1.32.0] - 2026-12-26

### Added
- **Storms and earthquakes** (ADR-0161). The new pipeline loads 1.8 million reports of tornadoes, hurricanes, floods, hail, heat and other storms in the USA since 1996, with deaths and damage by
  county and month, and the earthquakes of magnitude 4.5 and more worldwide. With a location dimension of counties, states, sea areas and countries. Without a key. With a dashboard and a project
  template. It needs access to `www.ncei.noaa.gov` and `earthquake.usgs.gov`.
- **What is new, every weekday morning** (ADR-0160). A button on the home page has the assistant sum up what is new in the data at 07:00 from Monday to Friday.
- **US counties** (ADR-0162). The new pipeline loads the people, the income, the output and the house prices of every county and state since 1969, and since 2021 how many were born, died and moved. With
  a location dimension of counties, to which the storms and their damage join. Without a key. With a dashboard and a project template. It needs access to `apps.bea.gov`, `www2.census.gov` and
  `www.fhfa.gov`.

### Changed
- A query that joins two tables over different codes is told the two columns that fit, without a table in between (ADR-0134). Small models correct it at once instead of repeating it.

### Fixed
- The assistant notices a query that sets a figure for twelve months against one for a single month, and names the column with the change since a year before (ADR-0157).

## [1.31.0] - 2026-12-26

### Added
- **Hedge funds and funding markets** (ADR-0158). The new pipeline loads what US hedge funds own, owe, earn and bet on by strategy since 2013, rates and volumes of the repo market by
  day, and what money market funds hold by month, from the US Office of Financial Research, without a key. With a dashboard and a project template. It needs access to
  `data.financialresearch.gov`.
- **Large economies and their forecasts** (ADR-0159). The new pipeline loads inflation, unemployment, interest rates, growth, trade, share prices and confidence of 51 countries by month and
  quarter since 2000, and what the OECD expects for the next two years, with a location dimension of countries and groups such as the euro area. Without a key. With a dashboard and a
  project template. It needs access to `sdmx.oecd.org`.
- **What is new in the data** (ADR-0160). The home page shows the newest value of numbers that people follow, such as interest rates, inflation, prices and debt, and what stands out:
  "the highest since Mar 1995", "a bigger fall than 97% of the changes before". The assistant answers "What is new in our data?" from the same numbers, and connected AI tools have
  `whats_new`. A plugin names such numbers in `Pipeline.headlines`.

## [1.30.0] - 2026-12-26

### Added
- **Complaints about banks and lenders** (ADR-0156). The new pipeline loads how many people complained about US banks, credit bureaus, lenders and debt collectors since 2012, by company,
  product, state, problem and quarter, from the Consumer Financial Protection Bureau, without a key. With a location dimension of states and their people, a dashboard and a project
  template. It needs access to `www.consumerfinance.gov`.
- **The assistant notices figures that must not be added up** (ADR-0157), such as the change since a year before, summed over several months. The model gets a note with the right
  condition.
## [1.29.0] - 2026-12-26

### Added
- **What the US government buys** (ADR-0153). The new pipeline **US government contracts** loads contracts by agency, industry, company, month and place of the work for ten fiscal years
  from USAspending.gov, without a key. Gold has a location dimension of states, territories and countries, and a dashboard shows maps, the largest companies and industries. It needs
  access to `api.usaspending.gov`.
- **Open interest and funding at other exchanges** (ADR-0152). The pipeline **Crypto** also keeps, once a day, the open interest of every coin on Hyperliquid
  (`gld_crypto.fct_coin_snapshot`) and its next funding rate there, at Binance and at Bybit (`gld_crypto.fct_venue_funding`). The history starts with your first run. The dashboard
  **Crypto overview** shows both; make it again from its template.

## [1.28.0] - 2026-12-26

### Added
- **The budget of the US government** (ADR-0150). The new pipeline **US government budget** loads taxes, customs duties and spending by month since 2015, and the cash by day since 2005,
  from the US Treasury, without a key. With a dimension of every tax and field of spending in plain words, the deficit, and a ready-made dashboard and project.
- **What companies do with their money** (ADR-0149). `gld_filings.fct_company_year` also has investments, free cash flow, dividends, share buybacks, pay in shares, cash and long-term debt of
  every US listed company, and the dashboard **Companies overview** shows them. Run the pipeline **Company filings** once with as many `years` as you have, and make the dashboard again
  from its template.
- **The assistant notices when a query answers another question** (ADR-0151), such as the biggest buyers of all years for "who sold the most in the last year", or a text in the wrong
  column. Found by asking the small open model about the full real tables.

## [1.27.0] - 2026-12-26

### Added
- **Foreign holders of American securities** (ADR-0146). The new pipeline **Foreign holders of US securities: Bronze → Silver → Gold** loads what 80 countries hold of US government
  debt, American stocks and bonds, and what Americans hold of theirs, by month since 2020, from the US Treasury. Gold has the location dimension
  `gld_foreign_holdings.dim_country`, shares and changes in a year in `fct_country_month`, and central banks next to private investors in `fct_sector_month`. A dashboard shows
  them on maps. It needs access to `ticdata.treasury.gov`.
- **Auctions of US government debt** (ADR-0147). The pipeline **US national debt** also loads every auction since 1993 into `gld_debt.fct_auction`: yield, demand and the kinds of
  buyers, next to the auctions before. The dashboard **US national debt** shows them; make it again from its template to get them. An installation with this pipeline gets the
  auctions with its next run, which also needs access to `www.treasurydirect.gov`.
- **What happens to companies** (ADR-0148). The pipeline **Company filings** also loads what the 300 largest companies filed with the SEC. `gld_filings.fct_company_event` says in plain
  words what they reported and when, such as a new manager, a cyber attack or a bankruptcy, and `fct_company_filing` has every filing with its link. The dashboard **Companies
  overview** shows it; make it again from its template. A run takes about two minutes longer; the parameter `filings` turns it off.

### Fixed
- The assistant understands tables that a model writes without the catalog, such as `gld_debt.fct_auction`. Small models repeated the query that failed.
- When two sources fit a question equally well, the assistant proposes the same one in every installation. Before, it depended on the order in which Python found the plugins.

## [1.26.0] - 2026-12-26

### Added
- **House prices of 57 countries** (ADR-0144). The pipeline **Central banks** also loads house prices by quarter, as they are and after inflation, from the Bank for International
  Settlements. Gold has them in `gld_central_banks.fct_country_quarter`, next to policy rates and inflation, and the dashboard **Central banks** shows them on a map. An
  installation with this pipeline gets them with its next run.
- **Maps of points** (ADR-0145). A map widget can draw a circle for each row of a query with `latitude` and `longitude`, as large as its value. The dashboards of weather and of
  banks have one.
- **US house prices** (ADR-0143). The new pipeline **US house prices: Bronze → Silver → Gold** loads the price indexes of the Federal Housing Finance Agency for the country, every
  state and 410 cities by quarter since 1975. Gold has the location dimension `gld_house_prices.dim_place`, the changes in one and five years and the distance to the highest
  price in `fct_place_quarter`, and the months of the country in `fct_place_month`. A dashboard shows them on maps. It needs access to `www.fhfa.gov`.
- **Maps of the states of the USA** (ADR-0142). A map widget colours countries or states. The dashboards of company reports and of banks show the states on a map.

### Changed
- **Wrong queries come back corrected** (ADR-0141). When the assistant's model asks one table for a column that another table of the query has, it gets the corrected query. When it
  filters a code on a name, such as the product code on wheat, it gets the code. Before, a small model repeated the same mistake until it gave up.

## [1.25.0] - 2026-12-26

### Added
- **Banks of the United States** (ADR-0140). The new pipeline **US banks: Bronze → Silver → Gold** loads every American bank with its city and coordinates, the figures of insured
  banks by quarter since 2015, and every failure since 1934, from the Federal Deposit Insurance Corporation. Gold has the dimensions `dim_bank` and `dim_state`, deposits, bad
  loans, profit and the losses that the books do not show in `fct_bank_quarter`, and `fct_bank_failure`. With a dashboard template.

### Changed
- **The assistant needs fewer steps** (ADR-0138). Its table search brings the columns of the best tables and how they join, so that it can write the query at once.
- **Queries that mix years are noticed** (ADR-0139). A query that joins two tables with yearly, monthly or daily rows, and does not say which year of one of them it wants, gets a
  note with the condition to add. Before, wheat per inhabitant in 2024 could come out with the population of 1960.
- **Missing data is always one click away** (ADR-0124). When the assistant's model gives up on a question that an installed pipeline could answer, engineers get the run to approve,
  also when the model does not name the pipeline.

## [1.24.0] - 2026-12-26

### Added
- **The assistant finds values that are written differently** (ADR-0136). When a query finds nothing because it asks for `wheat` and the table has `Wheat`, the assistant is told
  which values the table has, and asks again. A cast that is too small for a number is corrected, and a question may take 16 steps instead of 12.
- **Central banks** (ADR-0137). The new pipeline **Central banks: Bronze → Silver → Gold** loads the policy rates of 49 central banks by day and the inflation of 63 countries by
  month from the Bank for International Settlements. Gold has the location dimension `gld_central_banks.dim_country`, every raise and cut in `fct_rate_change`, and the rate,
  inflation and the real rate in `fct_country_month`. A dashboard **Central banks** shows them. It needs access to `data.bis.org`.

## [1.23.0] - 2026-12-26

### Added
- **How tables join** (ADR-0134). The page of a table lists the tables that it joins to and the columns, such as farm goods with the countries of the world and with their
  prices, and opens a query with both. The assistant and connected apps get the same with `describe_table`, and the SQL assistant with its tables. A pipeline plugin names its
  joins in `joins`; the lookups of metrics count too. New: `GET /catalog/tables/{ns}/{table}/joins`.
- **Wrong joins are noticed** (ADR-0134). When an assistant or a connected app joins two tables over columns that hold different codes, `run_sql` says so in `note`, with the
  joins that are right.
- **Electricity of the world** (ADR-0135). The new pipeline **Electricity of the world: Bronze → Silver → Gold** loads what about 210 countries make their electricity from, by
  year since 1985 and by month for about 90 of them, from Ember: solar, wind, nuclear, coal and more, imports, the clean share and greenhouse gases. Gold has the location
  dimension `gld_electricity.dim_country`, `gld_electricity.dim_source`, and facts by source and by country. A dashboard **Electricity of the world** shows them, with a map. It
  needs access to `files.ember-energy.org`.
- A dashboard **Harvests, prices and people** puts three sources together: farm goods of the USDA with prices and people of the World Bank, such as the harvest for each person
  on a map.

## [1.22.0] - 2026-12-26

### Added
- **Quarterly figures of US companies** (ADR-0130). The pipeline **Company filings: Bronze → Silver → Gold** also loads each quarter: revenue, operating income, profit,
  research and development, and earnings per share, in `gld_filings.fct_company_quarter`. Most companies do not report their last quarter by itself, so it is calculated
  from the year and marked with `is_calculated`. The dashboard **Companies overview** has a chart with the quarters of one company; dashboards that you made before stay as
  they are. A run takes about a minute longer. The parameter `quarters: false` leaves the quarters out.
- **What the interest on the US national debt costs** (ADR-0131). The pipeline **US national debt: Bronze → Silver → Gold** also loads the interest of each month since May
  2010, in `gld_debt.fct_interest_month`, with the sum of twelve months, and the dashboard **US national debt** has a chart of it. An installation that already has the debt
  gets all of it on the next run.
- **European economies by month** (ADR-0132). The new pipeline **European economies: Bronze → Silver → Gold** loads inflation, unemployment, government bond yields and
  industrial production of 38 European countries, the EU and the euro area from Eurostat. Gold has the location dimension `gld_europe.dim_country`, `gld_europe.dim_indicator`,
  `gld_europe.fct_indicator_month` and `gld_europe.fct_country_month`. A dashboard **European economies** shows them. It needs access to `ec.europa.eu`.
- **Maps on dashboards** (ADR-0133). The chart type **Map of countries** colours each country by a value. It finds countries by their ISO code or their English name, and no
  map service is asked. New dashboards **Countries of the world** and **European economies** have one. Before you go back to an earlier version, change such widgets to bars.

### Changed
- The assistant also proposes to load missing data when the model only names the pipeline and does not call the tool (ADR-0124). It starts only if you approve it.

### Fixed
- A dashboard that somebody opened before its data was loaded said for up to 20 minutes that the table does not exist, also after the pipeline had made it. The same could
  happen in the SQL editor and to a pipeline. An unknown name is now looked up a second time with a new connection.

## [1.21.0] - 2026-12-26

### Added
- **Real data on the home page** (ADR-0128). A list shows every source with its state. One click loads it, **Load all** loads everything that is missing, and a loaded
  source opens its dashboard. A source that needs a setting, as the SEC does, says which. Data with terms, as Numerai's, is loaded only by its own button. The same list is
  at `GET /pipelines/sources`. A pipeline plugin can name the address of such terms in `terms`.
- A new conversation with the assistant offers questions that the loaded data answers, such as how much the US national debt grew (ADR-0128). A pipeline plugin names one
  in `example`.
- **Real data stays up to date** (ADR-0129). **Keep up to date** gives a loaded source a schedule that fits the days on which it publishes, and **Keep all up to date**
  does so for all of them. The assistant proposes the same schedule when you ask it to keep a source up to date. A pipeline plugin names its schedule in `refresh`.
- **Countries of the world** (ADR-0125). The new pipeline **Countries: Bronze → Silver → Gold** loads 27 yearly figures of every country since 1960 from the World Bank,
  such as population, economic output, inflation and life expectancy. Gold has the location dimension `gld_countries.dim_country` (ISO codes, region, income group, capital,
  coordinates), `gld_countries.dim_indicator`, `gld_countries.fct_country_indicator` and `gld_countries.fct_country_year`. A dashboard **Countries of the world** shows it.
  It needs access to `api.worldbank.org`.
- **The US national debt** (ADR-0127). The new pipeline **US national debt: Bronze → Silver → Gold** loads what the US government owes from the US Treasury. Gold has
  `gld_debt.fct_debt_day` for each working day since 1993, `gld_debt.fct_security_month` by kind of security since 2001 with its interest, and `gld_debt.dim_security`.
  A dashboard **US national debt** shows it. It needs access to `api.fiscaldata.treasury.gov`.
- **Interest rates of the euro area** (ADR-0126). The pipeline **Interest rates: Bronze → Silver → Gold** also loads what euro area governments pay since 2004 from the
  European Central Bank. `gld_yields.fct_curve_day` has the rates next to those of the US and the distance between them, and the dashboard **Interest rates** shows both.
  It needs access to `data-api.ecb.europa.eu`. The parameter `euro_area: false` leaves it out.

### Changed
- The assistant is told once more when it gives up on data that a pipeline could load, or names the pipeline without proposing to run it (ADR-0124). When it still gives up,
  the answer ends with a sentence that names the pipeline.
- The tooltip of a scatter plot says which point it is, and the name of the horizontal axis is no longer cut off.

## [1.20.0] - 2026-12-26

### Added
- **The assistant offers to load data that is missing** (ADR-0124). Ask what a government bond pays before anybody has loaded interest rates, and it proposes the pipeline
  that loads them. A pipeline plugin names its `topics` for this. Connected apps get the same from `find_tables` and `search_catalog` as `not_loaded_yet`.
- **Interest rates** (ADR-0123). The new pipeline **Interest rates: Bronze → Silver → Gold** loads what US government bonds pay on each working day since 1990, from the
  US Treasury. Gold has `gld_yields.dim_maturity`, `gld_yields.fct_rate_day` and `gld_yields.fct_curve_day` with spreads and expected inflation. A dashboard
  **US interest rates** shows it. It needs access to `home.treasury.gov`.
- **Farm goods** (ADR-0122). The new pipeline **Farm goods: Bronze → Silver → Gold** loads what each country grows, uses, trades and stores of about 60 goods, from the
  US Department of Agriculture. Gold has `gld_agriculture.dim_country` (ISO code, region), `gld_agriculture.dim_product` and
  `gld_agriculture.fct_product_country_year` in tonnes. It joins to the commodity prices. A dashboard **Farm goods of the world** shows it. It needs access to
  `apps.fas.usda.gov`.
- **Commodity prices** (ADR-0121). The new pipeline **Commodity prices: Bronze → Silver → Gold** loads the World Bank's monthly prices of about 70 raw materials since
  1960. Gold has `gld_commodities.dim_commodity` (group, unit, what exactly is priced) and `gld_commodities.fct_commodity_month` with changes and an index. It joins to
  the futures positions of the same goods. A dashboard **Commodity prices** shows it. It needs access to `www.worldbank.org` and `thedocs.worldbank.org`.

### Changed
- Bar charts name every bar when there are 24 or fewer. Before, long names hid each other.
- **Ask** in the SQL editor also looks at the names of columns to choose its tables. With more tables than fit in a question, it could leave out the right one.

## [1.19.0] - 2026-12-26

This is the first published release after 1.16.0. It has the changes of 1.17.0 and 1.18.0 below, which were not published on their own.

### Added
- **Real company figures from the SEC** (ADR-0117). The new pipeline **Company filings: Bronze → Silver → Gold** loads revenue, profit, cash flow and assets of all US listed
  companies, year by year. Gold has `gld_filings.dim_company` (state, region, industry, ticker) and `gld_filings.fct_company_year` with a link to each
  filing. A dashboard **Companies overview** shows it. The SEC wants to know who asks, so set `OLH_SEC_CONTACT` first ([how](docs/operations.md)).
- **Crypto futures** (ADR-0118). The new pipeline **Crypto: Bronze → Silver → Gold** loads daily prices and hourly funding rates of the most traded coins from
  Hyperliquid. Gold has `gld_crypto.dim_coin` and `gld_crypto.fct_coin_day` with returns, volatility and funding. A dashboard **Crypto overview** shows it. It
  only reads public data: no key, no wallet, no orders. It needs access to `api.hyperliquid.xyz`.
- **Who holds US futures** (ADR-0120). The new pipeline **Futures positions: Bronze → Silver → Gold** loads the weekly report of the CFTC for about 400 markets, from corn
  and gold to interest rates and share indexes. Gold has `gld_positions.dim_market` and `gld_positions.fct_market_report` with net positions, changes and their place
  in the last three years. A dashboard **Futures positions** shows it. It needs access to `publicreporting.cftc.gov`.

### Fixed
- The full acceptance test of a release expected the earlier version of Trino. It now reads the version from the compose file.

### Changed
- **The Numerai pipeline loads the real tournament data** (ADR-0119): the newest 52 dates of version 6.0, downloaded by your installation, instead of generated rows. **Its first
  run removes the generated rows** from the Numerai tables; their earlier snapshots stay until they expire. `era` is now the date and `id` is Numerai's ticker. Tables
  and schedules keep their names. Train models again that learned from the generated rows. Numerai's terms apply to you. Submissions stay refused. It needs access
  to `api-tournament.numer.ai` and the file store that it points to.

## [1.18.0] - 2026-12-26

### Added
- **Real data from Bronze to Gold** (ADR-0115). The new pipeline **Weather: Bronze → Silver → Gold** loads the real daily weather of 52 US cities from NOAA, which
  is in the public domain. Gold has the location dimension `gld_weather.dim_location` (city, state, region, position, height) and the fact table
  `gld_weather.fct_daily_weather` that joins to it. A dashboard **Weather overview** shows it. It needs access to `www.ncei.noaa.gov`.
- **Checked answers** (ADR-0113). When the assistant got something right, an engineer clicks **This is right, use it from now on**, or picks a saved query
  in the SQL editor and writes the question it answers. The assistant then uses that query for everybody who asks the same, and the answer says who
  checked it. Good for what the tables do not say, such as which customers count as active. The Saved panel shows checked
  queries that stopped working, for example since a column was renamed. Connected apps have the tool `find_checked_queries`.
- **Share a restricted schema with a group** (ADR-0114). With SCIM provisioning, an admin picks a group of your identity provider under **Settings, Catalogs**.
  Its members can read the schema, and whoever leaves the group loses the access at once.

### Changed
- **The markets pipeline loads real data** (ADR-0116): the daily exchange rates of the European Central Bank for 29 currencies, instead of generated prices. `EURUSD` is the
  price of one euro in US dollars. **Its first run removes the generated rows** from the markets tables; their earlier snapshots stay until they expire. Pipeline,
  tables and schedules keep their names. Open, high, low, volume, `dollar_volume`, `range_pct`, sector and exchange have no values any more, and new
  installations do not have these columns. Without dates, a run loads the last 365 days. Train models again that learned from the generated prices. It needs access to
  `data-api.ecb.europa.eu`; `OLH_RATES_URL` names a mirror.
- Looking up the feature values of one entity opens only the files that can hold it, not the whole table.

### Fixed
- A goal for "website visits" goes on the metric `visits` that exists. The assistant sometimes proposed a second metric for the same number.
- When an identity provider changes a group in several steps and one is refused, the steps before it change roles and access at once.

## [1.17.0] - 2026-12-26

### Changed
- Newer engines: Polaris 1.10.0, Trino 484 and Ollama 0.40.26. The catalog's database keeps its layout, so going back to an earlier OpenLakehouse
  version works. Trino now returns the times in `$snapshots` and `$history` in UTC.
- About 40 Python and web packages are at their newest versions, among them pandas 3.1, scikit-learn 1.10, MLflow 3.19, dlt 1.34, FastAPI 0.168.5,
  XGBoost 3.5 and React Flow 13. marimo and Spark stay where they are, because their server and client versions must match.

### Fixed
- "Tell me when visits fall by more than 20%" leads to an alert. The small local model sometimes showed the numbers of the last months and stopped there.
- "From now on, import all files that arrive here" leads to a schedule, not to a question about which table to use.

## [1.16.0] - 2026-12-26

### Added
- **Review all metrics at once** (ADR-0108). Ask the assistant "is anything unusual this week?", or use **How the numbers are doing** on the Metrics
  page. Every metric is compared with its own history, and the unusual ones come first. It also works in a scheduled question, such as a summary every
  Monday. Connected apps have the tool `review_metrics`.
- **Forecast a metric** (ADR-0109). Ask "what will signups be next month?", or use **What comes next** on the page of a metric. It gives a value and a
  range for each coming day, week, month or quarter, and says how far off such forecasts were on the recent past. Connected apps have the tool
  `forecast_metric`.
- **Goals on metrics** (ADR-0111). Say "set a goal of at least 200 visits a month", or set it on the form of a metric. The page of the metric then shows
  how much there is so far, what to expect at the end, and whether that reaches the goal. "Are we on track this month?" answers it for all goals.
- **Ask from the Home page** (ADR-0112). It now starts with a question box and a few questions that fit your data, and shows how your goals are doing.
- **Share a restricted schema with people** (ADR-0110). Under **Settings, Catalogs**, an admin lets a chosen viewer or analyst read a restricted schema,
  such as salaries, without making them an engineer. The catalog enforces it. The assistant, connected apps, notebooks and dashboards still never show it
  to them.

## [1.15.0] - 2026-12-26

### Added
- **Set an alert by asking** (ADR-0106): "tell me when visits fall by more than 20%". The assistant proposes the alert with what the metric says now,
  and you confirm it.
- **Alerts for something unusual** (ADR-0107), when you do not know a limit. The platform compares the last day, week, month or quarter with the
  metric's own history, and shows the usual range: "Now 125, usually 160 to 200".

## [1.14.0] - 2026-12-26

### Added
- **Split a metric by columns of another table** (ADR-0103), such as revenue by the country of the customer. The platform writes the join, and no row
  is lost or counted twice. It works on the Metrics page, on dashboards, with the assistant and in connected apps.
- **Find out why a metric changed** (ADR-0104). Ask the assistant "why did revenue drop last month?", or open **What changed** on the Metrics page. The
  platform compares two periods in every dimension and shows the groups that made the difference. Connected apps have the tool `explain_metric_change`.
- **An alert says which groups made the difference** (ADR-0105), such as "by country: SE -60 (-60%)", on the home page and on the Metrics page. It is
  calculated when the alert reaches its limit, without a model.

### Changed
- Numbers in tables are aligned to the right.

### Fixed
- When the assistant offers to load a file instead of proposing it, or only notes what you want, it is told to propose it.
- An answer that comes from documents always names one: when the assistant forgets, the platform adds the file and page it read. The page is written
  out next to each passage, so that small models no longer mix it up.

## [1.13.0] - 2026-12-26

### Added
- **Load files by asking** (ADR-0102): add files in the assistant's chat, or name files that are already uploaded, and it proposes the run that loads
  them into a table. The proposal says what happens to the table, and you start it. Ask for every new
  file as well, and it also proposes a schedule that loads files as they are uploaded.
- Connected apps can list the uploaded files with the tool `list_files` (engineers only).
- Ask the assistant where the value of a column comes from, and it follows the column through all SQL models.

### Fixed
- Long titles of saved conversations no longer run into the chat.

## [1.12.0] - 2026-12-26

### Added
- **Read scans** (ADR-0101): scanned PDFs and pictures (PNG, JPEG, TIFF, WebP) can be loaded as documents. A small open model on your own machine
  reads them. Turn it on with `./olh assistant scans on` (1.8 GB).
- Documents that have not changed since the last load are not read again.
- One checkbox makes documents searchable by meaning as they are loaded, also when a file trigger loads them.

### Changed
- When the assistant asks a metric without a time column for days or months, the error says how to ask instead.
- When the assistant answers from documents, it is reminded to name the file and page next to the passages it found.

## [1.11.0] - 2026-12-26

### Added
- **Load documents** (ADR-0100): PDF, Word, PowerPoint, HTML, Markdown and text files become one row per passage, with the file and page. Made
  searchable by meaning, they let the assistant answer from them and name the source.
- **Search rows by meaning** (ADR-0099): make a table searchable with AI columns, then find rows by what their text says, on the Preview tab,
  over the API, and with the tool `search_rows` for the assistant and connected apps. The vectors come from the local embedding model,
  and rows that hold the words of the question move up.

### Changed
- The assistant uses a metric only for what it measures, and a proposed metric that lacks its table says so.

## [1.10.0] - 2026-12-26

### Added
- **Metrics** (ADR-0096): define a number such as revenue once, with its calculation, rows and columns to split by. The new Metrics page shows
  it over time or split, with the SQL, and puts it on a dashboard, where it follows the definition. The assistant and connected apps use the
  same definition through `list_metrics` and `query_metric`. Connected apps can ask you to define or change one with `request_metric`.
- **Suggest metrics** drafts metrics for a table from its columns and their descriptions. You pick one, check it and create it. A table's
  page lists its metrics.
- Ask the assistant to define or change a metric. It proposes one that was checked against the table, and you save it.
- **AI columns** (ADR-0098): the local model reads text in a table and writes a label, extracted values or a short text for each row to a new
  table. Try it on three rows first. Later runs only read new and changed rows, also by themselves when the table changes. The
  assistant proposes a run when you ask for one.
- **Alerts on metrics** (ADR-0097): set a limit on a value, or on its change from the period before. It is checked every day, and an alert is on
  your home page and in the menu, with a link that asks the assistant why.

### Fixed
- The assistant no longer proposes a pipeline run with parameters that the pipeline does not have.
- When the assistant describes one column, it no longer puts that text in the description of the whole table.

## [1.9.0] - 2026-12-26

### Added
- Coding agents that you connected can work on a whole project (ADR-0090): they read its SQL models, dashboards and notebooks as files with
  `get_project_files` and request changes to several at once with `request_project_changes`. You approve the diffs.
- The assistant drafts notebooks (ADR-0091): text, a query and a chart per step, which you create with one click and continue in the editor.
- **Build now** after you accept a change to SQL models builds those models and what depends on them (ADR-0092). A build can name several models.
- Add, rename, widen and drop columns of a table on its Schema tab (ADR-0094). You see first which models, dashboards, queries and pipelines
  use them, and can go back, also to get a dropped column with its values. Connected apps can ask for it with `request_column_changes`.
- **Follow a column** on the Lineage tab shows where its values come from and what is computed from them, through all SQL models, with the
  expression of each step (ADR-0095). Connected apps have it as `column_lineage`.
- The menu shows how many requests from connected apps wait for you.
- Each release now passes the full acceptance run before it is published, and has the report attached (ADR-0093).

### Changed
- DuckDB, the default SQL engine, is version 2.0.1 (was 1.5.6). Saved SQL keeps its results: settings keep what 2.0 changed for division by
  zero with `//` and `%`, for `~`, and for `x -> x + 1` (ADR-0089). Two rows of a `MERGE` source that match the same target row are now an error.
- In notebooks, plain DuckDB follows the 2.0 defaults, see [DuckDB's notes](https://duckdb.org/docs/2.0/operations_manual/migration).
- FastAPI 0.168.3, Dagster 1.13.35 and the Trino client 0.341.0.

### Fixed
- A request that waits for your approval is no longer hidden when 50 newer ones exist.

### Security
- SQL can no longer call DuckDB functions that change the engine, such as `enable_logging`, from within a `SELECT`.

## [1.8.0] - 2026-12-25

### Added
- History and undo for notebooks (ADR-0088): go back to before an editor session or another change, and restore deleted notebooks.
- Projects in Git (ADR-0087): export the SQL models, dashboards and notebooks of a project as text files and import them again, in the web app under
  Transforms, with the API, or with `python -m openlakehouse_sdk export` and `import`. An import shows the changes first.

### Fixed
- The schemas of SQL models (`mdl_…`) can be restricted too.
- The Python SDK reports its own version again; it said 1.0.1 since that release.

## [1.7.0] - 2026-12-25

### Added
- Restricted schemas: admins hide the tables of a schema from viewers and analysts under Settings, Catalogs. The catalog enforces it for
  every engine (ADR-0086). Downgrading makes restricted schemas readable again, see the ADR.

### Changed
- Asked by an engineer to change something, the assistant proposes the change more reliably instead of only offering it (ADR-0085).

### Fixed
- `CREATE TABLE … AS SELECT` works with DuckDB, the default engine of the SQL editor. It was refused because DuckDB wanted local files.

## [1.6.0] - 2026-12-25

### Added
- Undo for SQL models and dashboards (ADR-0084): every change keeps the version before it, and the new History view shows what changed
  and goes back. Deleted ones can be restored. You can also ask the assistant to undo a change to a model.

### Changed
- The assistant no longer proposes totals without saying what each total is for, puts a column's description on the column instead of
  the table, and recognizes the name of a pipeline when it looks for a table (ADR-0083).
- Asked to change a SQL model, the assistant no longer answers with a query instead.

### Fixed
- Asked who uses a column, the assistant no longer mistakes it for a table, and it no longer calls something safe to drop because
  nothing in OpenLakehouse uses it (ADR-0082).

## [1.5.0] - 2026-12-23

### Added
- A query that the assistant writes into its answer gets the same "Open in SQL editor" card as a proposed one (ADR-0077).
- On a failed build of SQL models, the assistant can propose the fix (ADR-0073). You see the change and decide whether to apply it.
- AI tools you connected can request a change to an existing SQL model with `request_model_edit` (ADR-0074). You approve the diff.
- The `model-eval` workflow scores a local model on GitHub's free runners (ADR-0075), and `./olh assistant eval --shard 1/4` asks
  only a part of the questions. A new case scores the explanation of failed runs.

### Changed
- The assistant fills in obvious chart fields when it drafts a widget, no longer overwrites a widget when it should add one, and tells
  viewers and analysts what only an engineer can do (ADR-0079).
- The assistant proposes what you asked for instead of asking whether it should, and makes fewer mistakes with aliases, counts and
  tables that do not exist (ADR-0078).
- Asked to start a pipeline whose last run failed, the assistant first says what must be fixed. It also stops repeating the same lookup.
- The assistant's model reads only the instructions for the tools that your role has (ADR-0076), so viewers and unattended work
  wait less for a local model.
- The engine checks every SQL model that the assistant or a connected app proposes, so its tables and columns exist.

### Fixed
- The assistant knows today's date (ADR-0080), so it can tell what is stale and what "last month" means.
- An answer that claims a change the assistant did not even propose goes back to the model (ADR-0081).

## [1.4.0] - 2026-12-22

### Added
- Ask the assistant a question on a schedule (ADR-0069), for example "are any data checks failing?" every morning at 7. The
  answers wait in one conversation that only you can read. It only looks things up; what it suggests waits for your approval.
- The home page shows the newest answers to your scheduled questions (ADR-0070), and the assistant offers a schedule when you say
  something like "tell me every weekday at 7 which checks fail".
- When a scheduled run fails for good, the assistant reads its log and writes on the run page why it failed (ADR-0071). It uses only
  the local model. `OLH_ASSISTANT_EXPLAIN_FAILURES=false` turns it off.
- The home page lists the pipelines whose latest run failed, with the assistant's explanation (ADR-0072). Agents get the same from
  the MCP tool `list_failing_pipelines`.

### Changed
- The `alerts` of `GET /overview` name each failing pipeline once, and no longer one that has succeeded since.
- The assistant tries a query before it suggests it, and checks it again when it finds no rows, which is how a join on the
  wrong column shows.
- The assistant may take 12 steps for an answer instead of 8 (`OLH_ASSISTANT_AGENT_MAX_STEPS`), so that it can correct itself.

### Security
- sqlparse 0.6.1, which fixes CVE-2026-112307 (in the API and MLflow images).

## [1.3.0] - 2026-12-22

### Fixed
- The assistant proposes a schedule even when you do not name it: it takes the pipeline's name.
- The assistant checks the numbers in its answers against what it looked up (ADR-0067). If a number is not there, it has to
  look it up, and if it still cannot show where the number comes from, the page warns you. A small
  local model can make numbers up.
- The assistant checks a SQL query before it suggests it, so the tables and columns exist.
- When the model runs out of context, the answer says so and how to give it more, instead of just stopping. This happens
  with your own Ollama server at its default setting.
- When a query uses a column that its table does not have, the assistant is told which tables have it, so it can join them.
- The assistant is told when it repeats a call that it already made, and a repeated proposal shows one card, not two.
- When a model stops without an answer, the assistant asks it to go on, and then to answer from what it has found.
- The assistant no longer stops with an error when the model leaves out a required detail, such as the project. The model
  is told what is missing and tries again.

### Added
- See what a change would break (ADR-0068): a table's Lineage tab lists the SQL models, dashboards, saved queries and
  pipelines that use it, and which columns. The assistant answers "what breaks if I remove this column?", and warns when
  a model change it proposes removes a column that something else uses. Connected AI tools get `table_usage`.
- The home page lists data checks that do not pass, across all tables (ADR-0066), and the assistant answers "are there any
  data quality problems?". Connected AI tools get the same list with `list_quality_issues`.
- The assistant proposes schedules, data tests and table descriptions (ADR-0065): ask for "daily_orders every morning at
  6" or "test that order_id is unique" and confirm the card. Nothing changes until you click.
- `./olh assistant eval` has 25 cases instead of 12 (ADR-0064). New ones cover follow-up questions, missing data, finding
  a table, instructions hidden in logs and role limits. `--all-questions` asks each case in three wordings.

### Changed
- The assistant answers the first question sooner on a local model (ADR-0063): the model reads its instructions as soon
  as you open the Assistant page, and people with the same role share that work.

## [1.2.0] - 2026-12-22

The assistant now drafts the work, and you confirm it: SQL models, dashboards and changes to both. AI tools you already
use can connect with your own account. Database migrations run when the API starts; no configuration changes are
needed. Deploy it with `OLH_VERSION=1.2.0` and `OLH_IMAGE_PREFIX=ghcr.io/joakimarvidsson/openlakehouse`.

### Security
- Updated docutils to 0.23.2 (CVE-2026-144963, CVE-2026-144966) and the web test dependency parse5 to 8.1.1
  (GHSA-wp8c-jm64-5g84).

### Added
- Connect AI tools with your own account (ADR-0051): MCP clients such as Claude Code, Cursor or VS Code now sign in
  through the browser (OAuth 2.1) instead of a pasted API token. Add `https://<host>/api/mcp`, approve the app on
  the consent page, and it works with your role. Settings, Connected apps lists the apps and disconnects them.
  API tokens keep working; `OLH_MCP_OAUTH_ENABLED=false` turns sign-in off.
- Agents can ask for changes (ADR-0052), opt-in with `OLH_MCP_WRITE_TOOLS=true`: a connected AI tool can request a
  pipeline run or table and column descriptions. Nothing changes until you approve the request on the Assistant
  page; approving runs it as you. Tools need the `mcp:write` permission, which the consent page shows.
- AI tools on the newest MCP version connect directly (ADR-0053): the server speaks MCP 2026-07-28 (no handshake,
  `server/discover`, checked routing headers) as well as the older versions, on the same URL.
- Agents can also ask for a pipeline schedule or new data tests on a SQL model (ADR-0054). These are approved on
  the Assistant page like other requests. AI tools can list SQL models with `list_models`.
- The assistant adds and changes widgets on your dashboards (ADR-0062): ask for "a KPI with the number of orders on
  Sales overview" and click Add widget. AI tools you connect can read dashboard definitions.
- The assistant proposes changes to existing SQL models (ADR-0061). It shows the difference and warns about removed
  columns, and nothing changes until you click Apply change. If somebody changed the model meanwhile, it is refused.
- AI tools you connect can ask you to create a SQL model or a dashboard (ADR-0060). The request shows the SQL, and
  nothing is created until you approve it on the Assistant page.
- The assistant drafts dashboards (ADR-0059): describe what you want to see, and it shows a dashboard draft with a
  Create dashboard button. It runs every query first, so the charts work when you create it.
- The assistant drafts SQL models (ADR-0058): ask an engineer's assistant for "a table of revenue per customer" and
  it checks the draft and shows it with a Create model button. Nothing is created until you click it.
- The assistant remembers your preferences (ADR-0057): when you say something like "always report amounts in EUR",
  it offers to remember it, and it saves the note only if you click Remember. The Assistant page lists the notes,
  and you can forget any of them.
- "Always allow" for routine runs (ADR-0056): when you approve a pipeline run that a connected app asked for, you
  can let that app start the same run again without asking (at most 6 times an hour). Settings, Connected apps
  lists these rules and removes them; disconnecting the app ends them.
- `./olh assistant eval` scores the configured model on the agent's tasks before you switch models (ADR-0055). It
  covers answers, a failed run, a pipeline proposal, prompt injection and a write refusal, on a built-in sample lake.

## [1.1.0] - 2026-12-18

AI-native workspace (milestone M9) and the first published release: 1.0.0 and 1.0.1 were prepared but never
published, and their changes are part of this release. Deploy it with `OLH_VERSION=1.1.0` and
`OLH_IMAGE_PREFIX=ghcr.io/joakimarvidsson/openlakehouse`.

### Added
- AI models, free first (ADR-0044): one provider chain for AI features, local first, then opted-in free cloud tiers
  serving open-weight models (OpenRouter, Cerebras, Groq, Hugging Face), with fallback on any failure. Answers say
  which provider and model replied. `./olh assistant enable` picks a current open model for the host's RAM
  (small `bonsai-2:9b`, medium `inkling-2-mini:26b-a5b`, large `qwen4:35b-a3b`); `./olh assistant models` lists them.
  See docs/ai-models.md.
- Workspace agent (ADR-0045): an Assistant page with a multi-turn chat that looks things up with the read-only tools
  your role allows (catalog, lineage, quality, pipelines, runs, read-only SQL), as you and audited. It proposes
  queries and pipeline runs; you open or approve them. Query results go only to a local model by default.
- Search by meaning (ADR-0049): the search box also lists tables related to what you typed, found by a local
  embedding model (`qwen3-embedding:0.6b`) from table and column descriptions. Agents get the same as `find_tables`.
- Data tests with AI (ADR-0048): "Suggest tests" in the SQL model editor drafts data tests from the query and the
  schemas it reads; each is validated like a saved test before it is added, and nothing is saved until you save.
- Failed runs: "Ask the assistant why" opens the Assistant with the question; it reads the run's step errors and
  last log lines (new `get_run` tool, also over MCP). Analysts' agents can profile tables (`profile_table`).
- Assistant conversations (ADR-0047): the Assistant shows which tools it is using while it works, and saves your
  conversations (visible only to you) so you can reopen, continue or delete them.
- Table documentation with AI (ADR-0046): "Suggest descriptions" on a table's Schema tab drafts a table description
  and column descriptions from names and types (never rows); data engineers edit and save them as Iceberg docs.

### Changed
- The web image is based on Debian trixie (`nginxinc/nginx-unprivileged:1.31.7-trixie`) instead of Alpine
  (ADR-0050): Alpine's arm64 packages lagged four high-severity busybox fixes by more than a day, which blocked the
  release. Health checks use curl.
- Default local model is `inkling-2-mini:26b-a5b` (was `qwen2.5-coder:7b`); reasoning is off for the local model by
  default (`OLH_ASSISTANT_REASONING_EFFORT`). Ollama 0.40.24.

### Documentation
- `docs/parity-matrix.md` is now `docs/capability-matrix.md`, listing capabilities by what they do; docs and ADRs no
  longer compare the project with a named commercial vendor.

### Fixed
- Spark image build falls back to Google's Maven Central mirror when Maven Central rate-limits (HTTP 429);
  the jars' SHA-512 checksums are still verified.

### Security
- Workflows hardened for a public repository (ADR-0043): every action pinned to a commit SHA, checkout without
  persisted credentials, and a test that keeps triggers, permissions and pins that way.
- SECURITY.md: only the latest release is supported (it still said pre-1.0).

## [1.0.1] - 2026-12-18

Prepared but never published (its image build stopped on the busybox findings above); included in 1.1.0.

### Added
- MCP resources (`olh://` URIs for namespaces, pipelines, tables, table schemas and lineage) and prompts
  (`explore_table`, `answer_with_sql`), with the same role checks and audit entries as the tools.

### Security
- Vite 8.3.4 → 8.3.7 (build tool of the web app; GHSA-p4f5-76q4-ffq7, critical, dev server only: the shipped
  nginx image does not run Vite).

### Changed
- CI runs acceptance and the arm64 image builds only for ready pull requests whose changes need them, and not again
  after merging (ADR-0042).
- The web image's bundle is built on the build host's platform (`--platform=$BUILDPLATFORM`): multi-platform builds
  no longer run Node under emulation, which crashed under QEMU.
- The release workflow completes a GitHub release that already exists for the tag (one drafted in GitHub's web
  interface creates the tag) instead of failing: it sets the notes and attaches the SBOM.
- The release workflow can also be run by hand on `main` with a version: it verifies, builds and publishes, then
  creates the tag on that commit. No tag push is needed.

## [1.0.0] - 2026-12-14

First release. Everything below is new in it: a self-hosted lakehouse on Apache Iceberg and Polaris with DuckDB,
Trino and Spark, pipelines and SQL models, notebooks, dashboards, MLflow-based machine learning, an AI assistant
and MCP server, single sign-on with SCIM, and operations tooling. Deploy it with `OLH_VERSION=1.0.0` and
`OLH_IMAGE_PREFIX=ghcr.io/joakimarvidsson/openlakehouse` (see docs/releasing.md), or build from this tag.

### Added
- Recovery runbook (`docs/runbook.md`) and `openlakehouse-api reset-password` to recover a local account from
  the host.
- arm64 images (ADR-0041): every released image is published for linux/amd64 and linux/arm64 (Apple silicon,
  Graviton, Ampere); CI builds all images for arm64 on every pull request.
- PyTorch and GPU training (ADR-0040): a `pytorch-mlp` model family for `train_tabular` (reproducible on CPU,
  stored without pickle); the Models page shows whether training can use a GPU; `./olh gpu enable` builds CUDA
  PyTorch and gives the training services the host's NVIDIA GPUs.
- SCIM provisioning and single logout (ADR-0039): an identity provider can create, update and deactivate users
  and groups at `/api/scim/v2` (set `OLH_SCIM_TOKEN`); Sign out ends every session of the user and, for single
  sign-on, the provider session; the provider can end workspace sessions over OpenID Connect back-channel logout.
- OpenTelemetry tracing (ADR-0038): set `OLH_OTEL_ENDPOINT`, or run `./olh tracing enable` for a local Jaeger, to
  see each request, query and pipeline run as a trace that continues into Polaris.
- Vulnerability scanning (ADR-0037): `scripts/vuln_scan.py` checks the Python and web locks and every container
  image for known vulnerabilities in CI and before a release is published.
- Online model serving (ADR-0036): `POST /api/ml/models/{name}/predict` scores a registered model by alias or
  version from given feature values or by looking entities up in its feature table, with the same results as batch
  inference; "Try a model" on the Models page.
- Per-user catalog principals (ADR-0035): the Data Explorer, SQL editor and MCP reach Polaris as the caller's own
  principal, scoped to their role; role changes and disabling reach Polaris at once. Admins can list principals
  at `GET /api/catalog/principals`. Switch off with `OLH_CATALOG_USER_PRINCIPALS=false`.
- Dev/test/prod catalog environments (ADR-0034): separate Polaris catalogs for dev and test next to prod; run
  pipelines, schedules and SQL against one, switch the Data Explorer between them, and promote a table's current
  snapshot (admin-only into prod). Configure with `OLH_CATALOG_ENVIRONMENTS` (default `dev,test`).
- MySQL 8.4 sources are covered end to end: a seeded MySQL service in the e2e fixtures and `test_21_mysql.py`.
- Feature views and point-in-time training sets (ADR-0033): name the features of any table by entity and event
  time, then build `gld_ml.training_<name>` from several views with no value from a label's future; Features page.
- Single sign-on with OpenID Connect (ADR-0032): "Sign in with …" on the login page, roles from the identity
  provider's groups at every sign-in, accounts created on first sign-in; tested against Keycloak.
- File-arrival triggers (ADR-0031): a schedule can watch `landing/<folder>/<glob>` and run a pipeline such as
  `ingest_file` once per new file, oldest first.
- Workspace assistant (ADR-0030): Ask panel in the SQL editor turns questions into checked SQL and explains
  queries, on a local model (`./olh assistant enable` runs Ollama) or any OpenAI-compatible endpoint. Sends schemas,
  never rows; never executes.
- Release engineering (ADR-0029): tag-driven release workflow that publishes versioned images to GHCR with SBOM
  and provenance attestations, `scripts/release_check.py`, `OLH_IMAGE_PREFIX` to deploy published images,
  contributor guide, code of conduct, issue and pull request templates, this changelog.
- Prometheus metrics endpoint and bundled Prometheus with starter alert rules in the full profile (ADR-0028).
- Table-change triggers: schedules that run a pipeline when watched Iceberg tables change (ADR-0027).
- SQL models: dbt-style SELECT models with `{{ ref() }}`, data tests, table and incremental (append or merge)
  materialization, and a Transforms page (ADR-0026).
- Read-only MCP server for AI assistants and a Settings → API tokens page (ADR-0025).
- Service accounts and API tokens, TLS front door with a local CA, encrypted scheduled backups with isolated
  restore, supply-chain checks (M6 part 1, ADR-0024).
- Numerai Classic domain with submissions refused on every path (M5, ADR-0023).
- MLflow tracking and registry, training and batch inference pipelines, Models page (M4).
- Trino and Spark engines, marimo notebooks, dashboards and table maintenance (M3).
- Pipelines as plugins, built-in scheduler, connectors, Pandera contracts; Dagster and Marquez in the full
  profile (M2).
- Iceberg lakehouse on RustFS with an Apache Polaris catalog, DuckDB SQL, and a unified React workspace (M0–M1).

### Security
- Upgraded dependencies and images with known vulnerabilities: Python base images 3.13.18 with OS security
  updates applied at build, nginx 1.31.7, MLflow 3.18.1, React Router 8.5.4, and certifi, filelock,
  gitpython, OpenTelemetry, pyasn1, semver and setuptools.
- Updated third-party images with fixed vulnerabilities: Postgres 17.12, RustFS 1.0.7, Apache Polaris 1.9.1 (and
  MySQL 8.4.13 in the test fixtures).
