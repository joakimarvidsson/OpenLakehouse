# 0184. Air quality in the USA and its measuring stations

- Status: Accepted
- Date: 2026-12-27

## Context
The Environmental Protection Agency (EPA) publishes what was measured in the air of the USA since 1980, in the public domain and without a key. It is daily, has a place for each value, and joins the counties and
states that are already here. It is also easy to read wrongly: stations came and went, the limits changed, and the yearly file repeats each monitor for every limit there ever was.

## Decision
- A new plugin `domains/air`, `air_medallion`, loads two files for each year, the air quality index of each county and day and the yearly figures of each monitor, and the file of all stations. A file is downloaded only
  when it changed.
- **Measuring stations are a dimension.** `dim_station` has name, city, county, state, metropolitan area, coordinates, height, surroundings and the years in which it measured. Every fact with a station joins it. The run
  stops if a day names a station that has no row there.
- **One figure for each pollutant,** the one that its limit of today is about, such as the fourth highest day for ozone. Of up to 30 rows for a monitor and year one is kept. All days count, those of wildfire smoke and
  dust storms too, because people breathed that air.
- **A trend has the same stations in all years.** `fct_trend` takes stations that measured in at least 75% of the years since 1980, 1990, 2000, 2010 or 2020, and fills a missing year from the years around it, which is how
  the EPA does it. An average over all stations would mostly show where stations were put.
- **`above_limit` is not a legal finding.** The EPA looks at three years and leaves out some days of smoke. The comment says so.
- **The category is computed from the index and has to be the one of the source.** If the EPA moves the borders, as it did in 2024 for all years, the run stops instead of mixing two scales.
- Stations of Mexico and Canada near the border are left out, and so is the street address of a station.

## Checked against the source
On 2026-12-27, change from the first year to 2025, ours and [the figure of the EPA](https://www.epa.gov/air-trends/air-quality-national-summary):

| | since 1980 | since 1990 | since 2000 | since 2010 |
|---|---|---|---|---|
| Ozone | -33% / -29% | -26% / -24% | -20% / -20% | -9% / -8% |
| PM2.5 | | | -44% / -45% | -25% / -26% |
| SO2 | -94% / -96% | -90% / -94% | -86% / -91% | -82% / -82% |
| CO | -85% / -88% | -79% / -81% | -67% / -70% | -29% / -38% |
| NO2 | -69% / -56% | -54% / -49% | -42% / -38% | -24% / -25% |
| PM10 | | +2% / -24% | -15% / +4% | +15% / +23% |

For PM10 a few places with dust storms decide the mean, so the choice of stations matters more than the air. `median_level` is there for it, and for lead.

## Alternatives
- The API of the Air Quality System: needs a registration with an e-mail address, and gives a state at a time.
- Hourly values: 100 times the size. A file for each pollutant and year can be added later in the same way.
- Loading the yearly county file of the EPA too: it follows from the days. The weekly test compares them.

## Consequences
- The newest data are some months old: on 2026-12-27 they end on 1 June 2026. `is_whole` marks years that are over.
- Counties without a station, about two of three, have no rows. The counties of Connecticut are the old ones, as in the source.
- **Rollback:** go back to the version before. The schemas `brz_air`, `slv_air` and `gld_air` can be deleted.
