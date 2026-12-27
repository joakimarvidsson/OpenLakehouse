# 0171. Every flight inside the USA, one row each

- Status: Accepted
- Date: 2026-12-27

## Context
The real data so far was mostly figures that an agency had added up already. A lakehouse is made for single events: millions of rows that people count in their own way. Flights are such data, they are
public, and nearly everybody has an opinion on them.

## Decision
- A new plugin `domains/flights`, `flights_medallion`, loads the on-time performance files of the US Bureau of Transportation Statistics: every flight inside the USA of airlines with at least 0.5% of the
  revenue there, back to October 1987. The default is 13 months, so that a month can be compared with the year before.
- **One row for each flight in Gold** (`fct_flight`), not only sums. All other facts are counted from it with the same expression, so "on time" means the same everywhere: arrived less than 15 minutes
  late. Cancelled and diverted flights are not on time. That is how the Bureau counts.
- **One partition for each month in every layer.** A month is replaced as a whole. The site says when a file changed, so a month that did not change is not downloaded (HTTP 304), checked or written
  again. Loading goes on where a stopped run ended.
- **28 of 110 columns.** The others repeat these in another form, or describe the few flights that were diverted more than once.
- **Location dimension.** The files have codes, cities and states, but no coordinates. Those come from OurAirports. An airport that is missing there keeps its city and state. A renamed airport is one place with two codes (West Palm Beach was PBI until July 2026 and is DJT now): `current_code` has the code of today, found among the keywords of the airport in the same city.
- **Checks:** every flight has to be in each of the facts once, and the causes of a delay have to add up to the delay (12 of 128,833 late flights in September 2026 did not). A month with more than 1% of
  bad rows stops the run.
- **Times are local**, as in the timetable, without a time zone: a flight that leaves at 8 leaves at 8 there. The arrival has no clock time, only its delay.

## Alternatives
- Live positions of aircraft: the free services forbid commercial use or ask for an account.
- Coordinates of the Bureau: only through a form, not as a file with a fixed address.

## Consequences
- A month comes about six weeks after its end.
- Regional airlines fly for the large ones under their own code: SkyWest's delays are not in those of Delta.
- Before June 2003 there are no causes of delays.
- **Rollback:** go back to the version before. The schemas `brz_flights`, `slv_flights` and `gld_flights` can be deleted.
