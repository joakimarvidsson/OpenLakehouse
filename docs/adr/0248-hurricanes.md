# 0248. Hurricanes

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0125 (countries), ADR-0140 (US banks, with the dimension of states)

## Context
The platform has the damage of storms in the USA, but not the hurricanes themselves. "Which was the strongest hurricane", "how often is Florida hit" and "was this a busy season" had no answer. The National Hurricane Center keeps the record, in the public domain and without a key.

## Decision
- `domains/hurricanes` reads HURDAT2, one file for the Atlantic since 1851 and one for the eastern and central Pacific since 1949, and the files of the forecasters for the storms since then. In spring the Center moves a season from these into HURDAT2, and the pipeline follows.
- **One row for each storm** (`fct_storm`) with its category, wind, pressure, days, energy, and the places it hit. Names return every six years, so `storm` is "Katrina (2005)".
- **Landfalls have a place.** The source has only a point. The state or country comes from shapes of the coasts, and the nearest coast within 80 km where the point is just off it.
- **Landfalls that the Center does not mark are worked out** from where the track meets the coast, and `is_worked_out` says so. The Center marks none in the Atlantic from 1976 to 1982 (Frederic, David, Allen) and in the newest season, and Iniki, which hit Hawaii in 1992, has no mark either.
- **Categories count only while it is a hurricane**, and a landfall has the category of that time, not the highest of its life.
- **A season is compared with the mean of 1991 to 2020**, the years that NOAA calls normal.
- Wind in miles and kilometres an hour is rounded to 5, as the Center does.
- The folder of this season is shown as plain lines. The shared reader of folders (`download.listing`) reads both forms now.

## Checked
On 2026-12-28: 88,868 places, 14 seconds. For 1991 to 2025, where the Center marks landfalls, we worked them out too: 59 of 62 hurricanes that hit a state of the USA, Puerto Rico or the US Virgin Islands were found. Three more came out that have no mark as a hurricane there: Iniki, Marilyn (1995) and Sandy (2012). For 2005 the season has 28 named storms, 15 hurricanes and 7 major ones, and the normal season 14.4 named storms and an energy of 123, as the Center says.

## What it cannot say
- Only the North Atlantic and the Pacific east of the date line. Typhoons and the cyclones of the Indian Ocean are not here.
- Before satellites (1966), storms far out at sea are missing, and before 1983 landfalls outside the USA are not complete.
- A point has one decimal, 11 km. Near a border, the neighbour can be named: the last landfall of Katrina, at the border of Louisiana and Mississippi, counts for Louisiana.
- A hurricane counts for the state where it came ashore, not for those that it reaches over land or passes at sea.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_hurricanes`, `slv_hurricanes` and `gld_hurricanes` can be deleted. Nothing else reads them.

## Alternatives considered
- IBTrACS has all oceans, but its terms for commercial use are not clear.
- The list of US hurricanes of NOAA names all states with hurricane winds, but is a page for people and stops years ago.
