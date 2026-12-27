# 0207. The climate of every US county since 1895

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0011 (medallion pipelines), ADR-0162 (US counties), ADR-0192 (maps of counties)

## Context
The platform has the daily weather of 52 cities. It could not say if a summer was unusual, where it gets warmer, or how a drought fits to harvests, storms and house prices of a county. NOAA publishes nClimDiv: monthly temperature,
precipitation and drought index of every county and state since 1895, public domain, without a key, made anew each month.

## Decision
- A domain of its own, `domains/climate`, pipeline `climate_medallion`. Ten text files (mean, high, low, precipitation and Palmer index, for counties and for states), 200 MB, of which only new ones are loaded. All must be of the same
  day, so that figures of two editions are never mixed.
- Degrees Celsius and millimeters, as in the weather tables. "Normal" is the mean of 1991 to 2020, the period of the weather services. A year that is not over is compared month by month, so that a missing December does not make it warm.
- The source numbers states in its own way, counts Washington, DC as a county of Maryland and has no names. The pipeline gives the numbers of the Census Bureau (FIPS) and names, so every county joins `gld_us_counties.dim_county`.
- States and the country are the source's own figures, which weigh by area. We do not average counties.
- No drought index for the whole country. The source has one, but it treats the country as one place: in November 2026 it said "extreme drought" (-5.4) while 28% of the counties were in severe drought. We give that share instead.

## Checks
- The mean temperature must lie in the middle of high and low, no month may be missing before the last year, and each county must be known. Otherwise nothing changes.
- The warmest year of the 48 states is 2024 with 55.5 °F and 31.6 inches of rain, as NOAA says.

## Consequences
- 4,957,226 county months, 413,364 county years. A full run takes about 30 seconds and 1.7 GB of memory.
- The figures are estimates on a grid of 5 km, corrected for stations that moved. They change a little with each edition.
- Connecticut has its eight counties of before 2022, not the planning regions of newer tables.
- Not chosen: heating and cooling degree days, and the other drought indices of the source. They follow from the same figures.
