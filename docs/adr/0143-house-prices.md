# 0143. US house prices by state and city

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0140 (banks and states), ADR-0142 (maps of states)

## Context
Banks, companies and their states are in Gold. What houses cost is what mortgages, banks and people depend on, and it differs from place to place. The Federal Housing Finance
Agency (FHFA) measures it for the country, its nine divisions, every state and 410 cities since 1975, from repeated sales of the same houses. The government's catalogue lists the
data [under CC0](https://catalog.data.gov/search?q=fhfa+house+price+index).

## Decision
- **One pipeline**, `house_prices_medallion`, loads the one file with every index (17 MB, no key). A file that is loaded already is not stored again.
- **Two indexes of the FHFA go on to Silver and Gold**: the one with sales and appraisals, which has all places since 1975, and the one from sales alone, which its headlines use.
  The others stay in Bronze: they are for the same places, and a query that adds them up would be wrong.
- **Places can be compared.** Each index starts at 100 in another year. In Gold, the average of 2000 is 100 for every place.
- Gold has the location dimension `dim_place` (country, division, state or city, with its state and division), `fct_place_quarter` with the changes in one and five years and the
  distance to the highest price so far, and `fct_place_month` for the country and its divisions.
- `dim_place` joins to the states of the banks.
- **Checks before Gold is written**: the country rose more than its slowest division and less than its fastest, and its months tell the same as its quarters. If not, the run stops
  and Gold stays as it was.
- The dashboard **US house prices** has two maps of the states.

## Alternatives
- S&P's Case-Shiller index: not free to pass on.
- Prices in dollars of private websites: their terms do not allow a copy.
- The FHFA's prices of counties and postcodes: once a year only, and experimental. A possible next step.

## Consequences
- An index says how prices changed, not what a house costs. The column comments say so.
- Before 1985 there were few sales in small states, and their figures jump. Nevada rose by 291% in a year of 1979. We keep them as the FHFA has them.
- "FHFA HPI" is a trademark of the agency. We name the agency as the source and call the data house prices.
- **Rollback:** an earlier version does not know the pipeline. Its tables stay and can be deleted.
