# 0209. The climate in the county profiles

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0188 (county profiles), ADR-0207 (climate of every county)

## Context
The county profiles say what people earn and how they live, but not how hot or wet a place is. So the second county most like San Francisco was Fairfax in Virginia, and "where is it warm in winter and are incomes high" needed two pipelines.

## Decision
- Three figures: the highest temperature of a day in July, the lowest in January, and the rain and melted snow of a year. July and January say more than the mean of a year, which is the same for a mild and an extreme place.
- Each is the **mean of ten years** that all have a reading. The weather of one year is not the climate. The figure of "five years before" is the mean of the ten years to then.
- `better` is empty: people disagree about what is good weather, so the score of the dashboard does not use it.
- A figure can name the rows it needs (`only`), so the pipeline reads two months of each year and not all twelve.

## Consequences
- On the full tables: 3,106 counties have the three figures, and the profiles are ready in 9 seconds. The county most like San Francisco is San Mateo, then Santa Clara, Alameda, Sonoma and Marin, all of them near it.
- The nine planning regions of Connecticut have no climate, because NOAA counts by the old counties.
- Existing installations get the figures with the next run of `county_profiles` after `climate_medallion`. Without it, the profiles say what is missing.
