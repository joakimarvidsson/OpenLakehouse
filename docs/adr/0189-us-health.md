# 0189. Health of US counties, causes of death and drug overdoses

- Status: Accepted
- Date: 2026-12-27

## Context
Counties had people, money, air, roads and what Medicare pays, but nothing about how healthy people are or what they die of. The Centers for Disease Control and Prevention (CDC) publish it as open data without a key.

## Decision
- A new plugin `domains/health`, pipeline `health_medallion`, with four data sets of `data.cdc.gov`:
  - **PLACES**, 40 health measures of the adults of each county. Each year has a data set of its own. The pipeline finds the newest by its name in the catalog of the site.
  - **Deaths from drug overdoses** by month, state and drug since 2015, and by month and county since 2020.
  - **Death rates** by quarter for 21 causes, by sex, age and state.
- **The current interface.** The older download of whole files was switched off by the operator of the site on 22 December 2026. The pipeline uses `/resource/<id>.csv`. A data set that did not change is not sent again.
- **`deaths` has the estimate of the CDC** for deaths that are not reported yet, `reported_deaths` has what is known. The newest reported numbers are always too low: they would show a fall that is not there.
- **New York has its city in it.** The source tells the city of New York as if it were a state and leaves it out of the state.
- **Names that say what they are**: `smoking` and `uninsured` in place of `CSMOKING` and `ACCESS2`. A measure that is new keeps the name of the source.
- **Facts of counties have the name of the place**, not only its code, so that a small model does not have to find the join.
- **Numbers of 1 to 9 stay hidden.** The source keeps them back to protect people. They are marked, never guessed or worked out from other tables.
- **Places are compared by shares as if ages were the same** (`pct`), against the mean of all counties. The figure of the CDC for the whole country is from the survey itself and is up to 5 points away from the counties,
  which are estimates.
- `county_profiles` has two more figures: adults in poor health, and adults without insurance.

## Checked
On 2026-12-27: 65,693 people died of an overdose in the 12 months to July 2026, 10.3% fewer than a year before, against 112,412 in the 12 months to June 2023. All states together are within 2% of the country, and a run
stops when they are not.

## What it cannot say
- Kentucky and Pennsylvania are missing in the measures of 2023, because they did not collect enough answers. Loneliness and needs were asked in 39 states and DC.
- Measures of counties are worked out from a survey of the state and the people of the county. They cannot show what a county did, and releases cannot be compared.
- Overdoses by county are counts. The CDC advises not to use them to say where people are at more risk.
- Drugs overlap: a death with fentanyl and cocaine counts for both.

## Alternatives
- CDC WONDER: more detail, but its users have to agree to terms for each question.
- Older releases of PLACES as a history: the CDC advises against comparing them.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_health`, `slv_health` and `gld_health` can be deleted.
