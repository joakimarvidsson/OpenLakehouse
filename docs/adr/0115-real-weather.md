# 0115. A medallion on real data: daily weather with a location dimension

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0011 (Pandera contracts), ADR-0013 (pipeline plugins), ADR-0020 (dashboard templates)

## Context
Both built-in medallion pipelines made up their rows. That shows that the platform works, but nobody learns anything from the result, and Gold had
no location dimension. The maintainer asked for real data only.

The data must be free to use, copy and publish by anybody, also commercially, because the repository is public. It has to need no account, keep
growing, be messy enough to need a Silver layer, and have real places.

## Decision
- **Source:** GHCN-Daily, the daily measurements that the US National Centers for Environmental Information (NOAA) publish. The pipeline
  `weather_medallion` in `domains/weather` asks their public web service, without a key.
- **Only stations of the US government** (`USW…`, `USC…`). Works of the US government are in the public domain. The data set also has stations of
  other countries, for which older notices limit commercial use (WMO Resolution 40), and of volunteers. Both are refused before a run starts.
- **By default 52 cities**, at least one in every state, and the last 365 days. That is about 18,500 rows and takes under half a minute.
- **Bronze** keeps the rows as delivered, as text. **Silver** checks each value rather than each row: what NOAA itself doubts, what is no number, and
  what is not believable goes to `slv_weather.daily_rejects` with the reason, and the rest of the day stays. Values become metric units.
- **Gold is a star schema.** `gld_weather.dim_location` has one row for each station with its city, state, Census region and division, position and
  height. `gld_weather.fct_daily_weather` joins to it on `location_id`. The run fails, and leaves Gold as it was, when a fact has no location.
- NOAA is about ten days behind and corrects values for weeks. Loading days again replaces them, so a daily schedule with `days = 30` keeps up.
- **Tests use real measurements too.** 160 rows of five stations, recorded from NOAA, are in the repository. The acceptance run asks a copy of them, so
  it does not depend on NOAA being up. A weekly workflow runs the pipeline against NOAA itself and notices when the format changes.

## Alternatives
- Weather of the whole world (GHCN-Daily without a limit, Open-Meteo): licences differ by country, or the free service is for non-commercial use.
- Earthquakes (USGS): public domain and live, but the location is a sentence such as "10 km SSW of ...", not a place to group by.
- World Bank indicators: real countries, but one value a year and an attribution licence.
- Keeping the history of a station that moves (a slowly changing dimension of type 2): not needed for these questions. Bronze has every position.

## Consequences
- The pipeline needs access to `www.ncei.noaa.gov`. `OLH_WEATHER_URL` names a mirror in a closed network. Without it, a run fails with the reason and
  nothing changes.
- Generated market prices and Numerai rows are still there. They are replaced or removed next.
- **Rollback:** delete the schemas `brz_weather`, `slv_weather` and `gld_weather`, or go back to an earlier snapshot of a table. Reverting the change
  removes the pipeline and leaves the tables.
