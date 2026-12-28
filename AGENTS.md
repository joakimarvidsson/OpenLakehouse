# Instructions for coding agents

Read `PROGRESS.md` first: it is the resume point (what is verified, what is next, known blockers).

## Ground rules
- Do not mark anything complete without an automated test that exercises it. Update
  `ACCEPTANCE.md`, `PROGRESS.md` and `apps/api/src/openlakehouse/capabilities.py` together.
- Never commit secrets, `.env*`, datasets, model artefacts or backups (see `.gitignore`).
- Never spend money, provision paid infrastructure, trade, transfer or submit predictions.
- Never weaken a security control or skip/disable a test to get green.
- Pin exact versions (Python in `pyproject.toml` + `uv.lock`, npm in `package-lock.json`,
  container images by full tag). Verify licenses before adding a dependency; record notable
  ones in `docs/research/licensing.md`.
- Significant decisions get an ADR in `docs/adr/` and a row in `DECISIONS.md`.
- If the kinds of rows of a table must not be added up or ranked together, say so in the description of the column that
  names the kind: "never add up", "never mix", "choose one" or "filter on it before you rank". The assistant is told by it.

## Layout
```
apps/api            FastAPI control plane (package `openlakehouse`)
apps/web            React/TypeScript unified workspace
domains/markets     Markets plugin (real daily exchange rates from the European Central Bank)
domains/crypto      Crypto futures plugin (daily prices and funding from Hyperliquid, read only)
domains/positions   Futures positions plugin (real weekly reports of the CFTC, market dimension)
domains/commodities Commodity prices plugin (real monthly prices of the World Bank, commodity dimension)
domains/agriculture Farm goods plugin (real harvests, trade and stocks of the USDA, country and product dimensions)
domains/yields      Interest rates plugin (real daily rates of US and euro area government bonds, maturity dimension)
domains/debt        Debt plugin (the US national debt by day and by kind of security, and the US budget by month, both with a dimension)
domains/europe      Europe plugin (monthly prices, jobs, interest and industry from Eurostat, location dimension)
domains/electricity Electricity plugin (what every country makes its electricity from, from Ember, location dimension)
domains/centralbanks Central banks plugin (policy rates and inflation of the Bank for International Settlements, location dimension)
domains/banks       US banks plugin (banks, quarters and failures of the FDIC, location dimensions of banks and states)
domains/housing     US house prices plugin (indexes of the FHFA for states and cities, location dimension)
domains/holdings    foreign holders of US securities plugin (Treasury International Capital, location dimension)
domains/contracts   US government contracts and grants plugin (USAspending.gov, location dimension of states and countries)
domains/complaints  Complaints about banks and lenders plugin (CFPB, location dimension of US states)
domains/funding     Hedge funds and funding markets plugin (Office of Financial Research, strategies, repo, money market funds)
domains/economies   Large economies plugin (OECD, months, quarters and forecasts, location dimension)
domains/hazards     Storms and earthquakes plugin (NOAA, USGS, damage by county, location dimension)
domains/counties    US counties plugin (BEA, Census Bureau, FHFA, location dimension by FIPS)
domains/flights     US flights plugin (Bureau of Transportation Statistics, one row for each flight, location dimension of airports)
domains/loans       US small business loans plugin (Small Business Administration, one row for each loan and how it ended)
domains/medicare    US Medicare and Medicaid plugin (spending on each drug, care by state and county)
domains/elections   US election campaign money plugin (candidates, PACs, outside spending, races)
domains/climate     US climate plugin (temperature, rain and drought of each county and month since 1895)
domains/businesses  US businesses plugin (businesses, jobs and wages by industry in each county since 2012)
domains/homes  New homes plugin (building permits of each US county since 1990 and state since 1980, and this year so far)
domains/nonprofits  US nonprofits plugin (every tax-exempt organization with its field, revenue and assets)
domains/football  International football plugin (every match since 1872, rating of each team, measured forecast)
domains/conflicts  War and organized violence plugin (every known event since 1989 with place, parties and deaths)
domains/refugees  Refugees and asylum plugin (who fled from where to where since 1951, returns, decisions on asylum)
domains/medicines Prices of medicines plugin (what US pharmacies pay each month since 2013, brands against generics)
domains/households How Americans live plugin (rent, incomes, poverty, jobs, commutes, schooling by state, city and county)
domains/planet      How the planet changes plugin (temperature since 1850, CO2 and methane in the air, sea ice, sea level)
domains/population  Population plugin (people of every country since 1950 and the UN's forecast to 2100, by age)
domains/space       Space plugin (every rocket launch into orbit since 1957, launch sites, satellites and debris, from GCAT)
domains/wealth      Wealth plugin (who owns the wealth of US households since 1989, by wealth, income, age, generation and race)
domains/borders     Borders plugin (people, cars and trucks that enter the USA by land from Mexico and Canada, by port and month)
domains/hurricanes  Hurricanes plugin (every hurricane of the Atlantic since 1851 and the eastern Pacific since 1949, with track and landfalls)
domains/foods       Foods plugin (what is in 13,600 foods: calories, protein, vitamins, minerals and portions, USDA FoodData Central)
domains/occupations Occupations plugin (1,000 occupations with skills, tasks and software, O*NET, and AI use in them, Anthropic Economic Index)
domains/mortgages    Mortgages plugin (US mortgage applications by year, state, lender and group, HMDA data of the CFPB)
domains/roads       US road deaths and vehicle recalls plugin (crashes, who died, alcohol, speed, defects)
domains/air         US air quality plugin (index of each county and day, measuring stations, pollutants, trends)
domains/moves       US moves plugin (who moves from which county and state to which, with ages and incomes, from tax returns)
domains/colleges    US colleges plugin (place, students, price, debt and earnings of each college and program, from the College Scorecard)
domains/places      US county profiles plugin (figures of the other domains in one row for each county, ranks, similar counties)
domains/health      US health plugin (health measures by county, causes of death and drug overdoses by month, from the CDC)
domains/regulations US regulations plugin (rules, proposed rules and executive orders, from the Federal Register)
domains/aimodels    AI models plugin (models, benchmarks, chips, data centers and companies, from Epoch AI)
domains/vulnerabilities Security flaws plugin (known flaws of software, makers, attacks and ransomware, from the NVD, CISA, EPSS and CWE)
domains/emissions   Emissions of countries plugin (Global Carbon Budget, location dimension of countries and groups)
domains/countries   Countries plugin (real yearly figures of the World Bank, location dimension)
domains/filings     Company filings plugin (real yearly and quarterly figures from the SEC, company dimension)
domains/weather     Weather plugin (real daily measurements from NOAA, location dimension)
infra/compose       Docker Compose deployment (lite profile)
tests/e2e           End-to-end + security tests (run in a container on the platform network)
tests/browser       Playwright browser tests
scripts/            backup, restore, e2e runner, acceptance
docs/               ADRs, research, API contract, operations
```

## Commands
```bash
uv sync                                   # Python env for all workspace packages + dev tools
uv run ruff check apps domains packages tests      # lint
uv run pytest apps domains packages -q -n auto --dist loadfile             # unit tests
cd apps/web && npm ci && npm test && npm run build
./olh up / ./olh down / ./olh status      # deploy / stop / health
scripts/test-e2e.sh                       # e2e against running stack
# CI (ADR-0042): keep PRs draft while iterating; mark ready once to run acceptance; dispatch full profile rarely.
scripts/acceptance.sh                     # full acceptance run from scratch (destroys the 'olh-acc' project only)
```

## Adding a pipeline / connector
Create a package under `domains/<name>` depending on `openlakehouse-api`, implement a
`openlakehouse.pipelines.base.Pipeline`, register it under the `openlakehouse.pipelines`
entry-point group, add it to the uv workspace (the API image installs every domain by itself), and add unit tests that
don't need services plus an e2e test. Give a new domain a heading in `scripts/data_catalog.py` and run it: it writes
`docs/data.md`.

## Environment notes (sandboxed agents)
- If image builds fail TLS verification behind a proxy, set `OLH_BUILD_CA_BUNDLE=/path/to/ca.pem`
  in `.env` (passed as a BuildKit secret; not baked into images).
- `pkill -f`/`pgrep -f` with a pattern that appears in your own command line kills your shell;
  use the `[u]vicorn` bracket trick.
