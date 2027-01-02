# Real data

<!-- Written by scripts/data_catalog.py from the pipelines themselves. Do not edit it by hand. -->

69 pipelines load real data from its original source into Bronze, Silver and Gold, with 383 Gold tables in all. Nothing is generated, and no source needs an account or a key. Load one on its page under **Pipelines**, or all that are missing with **Load all** on the home page. Each has a schedule that keeps it up to date, and most have a dashboard that is ready to use.

What each source allows stands in [licensing.md](research/licensing.md), and each table names its source. Sizes, times and settings for mirrors stand in [operations.md](operations.md). Some data of the SEC needs a contact in `OLH_SEC_CONTACT`, because the SEC asks programs for one.

## Companies and markets

| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |
|---|---|---|---|---|---|
| Commodity prices | [worldbank.org](https://www.worldbank.org/en/research/commodity-markets) | 2 | Commodity prices | How did the gold price and the copper price change over the last year? | `commodities_medallion` |
| Company filings | [data.sec.gov](https://data.sec.gov/api/xbrl/frames) | 6 | Companies overview | Which ten listed companies have the highest net income? | `filings_medallion` |
| Crypto | [api.hyperliquid.xyz](https://api.hyperliquid.xyz/info) | 4 | Crypto overview | Which coins had the highest funding rate in the last week? | `crypto_medallion` |
| Foreign holders of US securities | [home.treasury.gov](https://home.treasury.gov/data/treasury-international-capital-tic-system) | 3 | Foreign holders of US securities | Which foreign holders of US government debt sold the most in the last year? | `foreign_holdings_medallion` |
| Fund holdings | [sec.gov](https://www.sec.gov/data-research) | 5 | What large investors hold | What are the ten largest holdings of Berkshire Hathaway? | `holders_medallion` |
| Futures positions | [publicreporting.cftc.gov](https://publicreporting.cftc.gov/resource/6dca-aqww) | 2 | Futures positions | In which commodity futures do hedge funds hold the largest net long positions? | `positions_medallion` |
| Hedge funds and funding markets | [financialresearch.gov](https://www.financialresearch.gov) | 9 | Hedge funds and funding markets | Which hedge fund strategy borrows the most for each dollar of its investors? | `funding_medallion` |
| Insider trades | [sec.gov](https://www.sec.gov/data-research) | 6 | What insiders buy and sell | Which ten companies had the most insiders buying shares at the market in the newest month? | `insiders_medallion` |
| Interest rates | [home.treasury.gov](https://home.treasury.gov/resource-center/data-chart-center/interest-rates), [data-api.ecb.europa.eu](https://data-api.ecb.europa.eu/service/data/YC) | 3 | Interest rates | Is the yield curve inverted in the US or in the euro area? | `yields_medallion` |
| Markets | [data-api.ecb.europa.eu](https://data-api.ecb.europa.eu/service/data/EXR) | 2 | Markets overview | Which exchange rates moved the most against the euro in the last month? | `markets_medallion` |
| Numerai Classic ([terms](https://numer.ai/terms) to agree to) | [api-tournament.numer.ai](https://api-tournament.numer.ai) | 1 | – | How many stocks does each of the newest dates of the Numerai data have? | `numerai_medallion` |
| Private offerings | [sec.gov](https://www.sec.gov/data-research) | 6 | Who raises private money | In which industries did companies raise the most private money in the newest quarter? | `offerings_medallion` |
| Stress in financial markets | [financialresearch.gov](https://www.financialresearch.gov/financial-stress-index/) | 2 | Stress in financial markets | How stressed are the financial markets now, compared with 2008? | `market_stress_medallion` |
| US banks | [api.fdic.gov](https://api.fdic.gov/banks) | 4 | Banks of the United States | Which large US banks have the most uninsured deposits? | `us_banks_medallion` |
| US company profiles | made from other tables here | 4 | US company profiles | Which companies are most like NVIDIA? | `company_profiles` |
| US small business loans | [data.sba.gov](https://data.sba.gov) | 9 | US small business loans | In which industries do small business loans fail the most often? | `loans_medallion` |
| US stock trading activity | [sec.gov](https://www.sec.gov/data-research) | 3 | How US stocks are traded | Which ten US stocks had the most shares traded in the newest month? | `trading_medallion` |

## Economies

| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |
|---|---|---|---|---|---|
| Central banks | [data.bis.org](https://data.bis.org/topics/CBPOL) | 4 | Central banks | Which central banks raised their interest rate this year? | `central_banks_medallion` |
| CO2 and greenhouse gases of countries | [ourworldindata.org](https://ourworldindata.org/co2-and-greenhouse-gas-emissions) | 2 | Emissions of countries | Which countries emit the most CO2 per person? | `emissions_medallion` |
| Countries | [api.worldbank.org](https://api.worldbank.org/v2) | 4 | Countries of the world | Which ten countries have the highest life expectancy? | `countries_medallion` |
| Currencies of the world | [data.bis.org](https://data.bis.org/topics/XRU) | 4 | Currencies of the world | Which currencies lost the most against the dollar in a year? | `currencies_medallion` |
| Electricity of the world | [ember-energy.org](https://ember-energy.org/data/yearly-electricity-data/) | 6 | Electricity of the world | Which countries make the largest share of their electricity from solar? | `electricity_medallion` |
| European economies | [ec.europa.eu](https://ec.europa.eu/eurostat) | 4 | European economies | Which EU countries have the highest inflation now? | `europe_medallion` |
| Farm goods | [apps.fas.usda.gov](https://apps.fas.usda.gov/psdonline/downloads/psd_alldata_csv.zip) | 3 | Farm goods of the world | Which countries have the largest coffee harvest? | `agriculture_medallion` |
| Large economies and their forecasts | [data-explorer.oecd.org](https://data-explorer.oecd.org) | 5 | Large economies and their forecasts | Which countries does the OECD expect to grow the most next year? | `economies_medallion` |
| What countries owe | [data.bis.org](https://data.bis.org/topics/TOTAL_CREDIT) | 2 | What countries owe | Which countries have the most household debt compared with GDP? | `credit_medallion` |

## Governments and elections

| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |
|---|---|---|---|---|---|
| Daily money of the US government | [fiscaldata.treasury.gov](https://fiscaldata.treasury.gov/datasets) | 5 | Daily money of the US government | How much does the US government spend on Social Security each month? | `government_cash_medallion` |
| US election campaign money | [fec.gov](https://www.fec.gov) | 9 | Money in US elections | Which Senate race cost the most? | `elections_medallion` |
| US government budget | [fiscaldata.treasury.gov](https://fiscaldata.treasury.gov/datasets) | 4 | US government budget | How much did the US government earn with customs duties in the last twelve months? | `budget_medallion` |
| US government contracts | [api.usaspending.gov](https://api.usaspending.gov) | 9 | US government contracts | Which companies got the most US government contracts in 2025? | `contracts_medallion` |
| US government grants | [api.usaspending.gov](https://api.usaspending.gov) | 9 | US government grants | Which states get the most federal grants for each person, without Medicaid? | `grants_medallion` |
| US national debt | [fiscaldata.treasury.gov](https://fiscaldata.treasury.gov/datasets), [treasurydirect.gov](https://www.treasurydirect.gov/auctions/) | 5 | US national debt | How much did the US national debt grow in the last year? | `debt_medallion` |
| US rules, proposed rules and executive orders | [federalregister.gov](https://www.federalregister.gov) | 8 | Rules of the US government | Which proposed rules can people still comment on? | `regulations_medallion` |

## People and work

| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |
|---|---|---|---|---|---|
| Complaints about banks and lenders | [consumerfinance.gov](https://www.consumerfinance.gov/data-research/consumer-complaints) | 7 | Complaints about banks and lenders | Which banks have the most complaints about credit cards? | `complaints_medallion` |
| Country profiles | made from other tables here | 4 | Country profiles | Which countries are most like Portugal? | `country_profiles` |
| How Americans live | [www2.census.gov](https://www2.census.gov/programs-surveys/acs) | 5 | How Americans live | In which big city do tenants pay the most of their income for rent? | `households_medallion` |
| New homes in the USA | [census.gov](https://www.census.gov/construction/bps/) | 6 | New homes in the USA | Which counties got the most new homes this year? | `homes_medallion` |
| Occupations and AI | [onetcenter.org](https://www.onetcenter.org/database.html), [huggingface.co](https://huggingface.co/datasets/Anthropic/EconomicIndex) | 9 | Occupations and AI | Which occupations use AI the most? | `occupations_medallion` |
| Population of the world to 2100 | [population.un.org](https://population.un.org/wpp) | 5 | Population of the world to 2100 | How many people will live in Nigeria in 2050? | `population_medallion` |
| Refugees and asylum | [unhcr.org](https://www.unhcr.org/refugee-statistics/) | 2 | Refugees and asylum | Which countries host the most refugees? | `refugees_medallion` |
| US businesses and jobs by industry | [census.gov](https://www.census.gov/programs-surveys/cbp.html) | 10 | US businesses and jobs | What industries is Clark, Nevada known for? | `businesses_medallion` |
| US colleges | [collegescorecard.ed.gov](https://collegescorecard.ed.gov/data/) | 8 | Colleges in the USA | Which bachelor's degrees pay the most four years later? | `colleges_medallion` |
| US counties | [apps.bea.gov](https://apps.bea.gov/regional/downloadzip.htm), [census.gov](https://www.census.gov/programs-surveys/popest.html), [fhfa.gov](https://www.fhfa.gov/data/hpi) | 3 | US counties | Which counties of Texas gained the most people last year? | `us_counties_medallion` |
| US county profiles | made from other tables here | 5 | US county profiles | Which counties are most like Travis, Texas? | `county_profiles` |
| US house prices | [fhfa.gov](https://www.fhfa.gov/data/hpi) | 3 | US house prices | In which states did house prices rise most in the last year? | `house_prices_medallion` |
| US mortgages | [ffiec.cfpb.gov](https://ffiec.cfpb.gov/data-browser/) | 6 | US mortgages | In which states do lenders refuse mortgages the most often? | `mortgages_medallion` |
| US moves and incomes | [irs.gov](https://www.irs.gov/pub/irs-soi) | 8 | Moves and incomes in the USA | Which states lost the most people to other states? | `moves_medallion` |
| US nonprofits | [irs.gov](https://www.irs.gov/charities-non-profits/exempt-organizations-business-master-file-extract-eo-bmf) | 4 | US nonprofits | Which nonprofits have the most revenue? | `nonprofits_medallion` |
| US state profiles | made from other tables here | 5 | US state profiles | Which states are most like Oregon? | `state_profiles` |
| Who owns the wealth of the USA | [federalreserve.gov](https://www.federalreserve.gov/releases/z1/dataviz/dfa/) | 5 | Who owns the wealth of the USA | How much of the wealth of the USA do the top 1% own? | `wealth_medallion` |

## Health and food

| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |
|---|---|---|---|---|---|
| Prices of medicines in US pharmacies | [data.medicaid.gov](https://data.medicaid.gov/nadac) | 2 | Prices of medicines in US pharmacies | Which brands cost most compared with their generic? | `medicines_medallion` |
| US health, causes of death and drug overdoses | [data.cdc.gov](https://data.cdc.gov) | 11 | Health in the USA | How did deaths from fentanyl change in the last year? | `health_medallion` |
| US Medicare and Medicaid | [data.cms.gov](https://data.cms.gov) | 10 | Medicare and Medicaid | Which drugs does Medicare spend the most on? | `medicare_medallion` |
| What is in food | [fdc.nal.usda.gov](https://fdc.nal.usda.gov/) | 6 | What is in food | Which foods have the most iron in a portion? | `foods_medallion` |

## Earth, weather and space

| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |
|---|---|---|---|---|---|
| How the planet changes | [ncei.noaa.gov](https://www.ncei.noaa.gov/products/land-based-station/noaa-global-temp), [gml.noaa.gov](https://gml.noaa.gov/ccgg/trends), [nsidc.org](https://nsidc.org/data/g02135), [star.nesdis.noaa.gov](https://www.star.nesdis.noaa.gov/socd/lsa/SeaLevelRise) | 7 | How the planet changes | How much sea ice is left in the Arctic in September? | `planet_medallion` |
| Hurricanes since 1851 | [nhc.noaa.gov](https://www.nhc.noaa.gov/data/) | 6 | Hurricanes | Which hurricanes hit Florida as a major hurricane? | `hurricanes_medallion` |
| Planets around other stars | [exoplanetarchive.ipac.caltech.edu](https://exoplanetarchive.ipac.caltech.edu) | 3 | Planets around other stars | Which telescope found the most planets around other stars? | `exoplanets_medallion` |
| Rocket launches and satellites | [planet4589.org](https://planet4589.org/space/gcat) | 8 | Rockets, satellites and space debris | How many rockets did SpaceX launch in 2025? | `space_medallion` |
| Storms, their damage and earthquakes | [ncei.noaa.gov](https://www.ncei.noaa.gov/stormevents/), [earthquake.usgs.gov](https://earthquake.usgs.gov) | 5 | Storms and earthquakes | Which counties had the most damage by hail in the last ten years? | `hazards_medallion` |
| US air quality | [aqs.epa.gov](https://aqs.epa.gov/aqsweb/airdata) | 7 | Air quality in the USA | Which counties had the most days of unhealthy air last year? | `air_medallion` |
| US climate since 1895 | [ncei.noaa.gov](https://www.ncei.noaa.gov/products/land-based-station/us-climate-divisions) | 7 | US climate since 1895 | Which counties got warmer the fastest since 1970? | `climate_medallion` |
| Weather | [ncei.noaa.gov](https://www.ncei.noaa.gov/access/services/data/v1/daily-summaries) | 2 | Weather overview | Which five cities had the most rain in the last 30 days of our weather data? | `weather_medallion` |

## Travel, technology and more

| Data | Source | Gold tables | Dashboard | A question it answers | Pipeline |
|---|---|---|---|---|---|
| AI models, chips and data centers | [epoch.ai](https://epoch.ai/data) | 17 | AI models and data centers | Which open AI models with fewer than 40 billion parameters are the most capable? | `ai_models_medallion` |
| International football | [github.com](https://github.com/martj42/international_results) | 7 | International football | Which national football teams are the strongest today? | `football_medallion` |
| Security flaws and attacks | [nvd.nist.gov](https://nvd.nist.gov/vuln/data-feeds), [cisa.gov](https://www.cisa.gov/known-exploited-vulnerabilities-catalog), [first.org](https://www.first.org/epss), [cwe.mitre.org](https://cwe.mitre.org) | 9 | Security flaws and attacks | Which makers had the most security flaws used in attacks this year? | `vulnerabilities_medallion` |
| US flights | [transtats.bts.gov](https://transtats.bts.gov), [ourairports.com](https://ourairports.com/data) | 8 | US flights | Which airline was late the most often last month? | `flights_medallion` |
| US road deaths and vehicle recalls | [static.nhtsa.gov](https://static.nhtsa.gov) | 10 | Road deaths and recalls | In which states are the most pedestrians killed? | `roads_medallion` |
| War and organized violence | [ucdp.uu.se](https://ucdp.uu.se/downloads/) | 4 | War and organized violence | In which countries did most people die in wars last year? | `conflicts_medallion` |
| Who enters the USA by land | [data.bts.gov](https://data.bts.gov/Research-and-Statistics/Border-Crossing-Entry-Data/keg4-3bc2) | 5 | Who enters the USA by land | Which are the busiest border crossings from Mexico into the USA? | `borders_medallion` |
