# 0181. Road deaths and vehicle recalls in the USA

- Status: Accepted
- Date: 2026-12-27

## Context
The National Highway Traffic Safety Administration (NHTSA) publishes every crash on public roads in which somebody died since 1975, and every vehicle recall since 1966, as works of the US government, without a key.
Few public datasets have as much detail over 50 years. The codes changed many times in that period, and most copies on the internet mix them up.

## Decision
- A new plugin `domains/roads`, `roads_medallion`, loads the 50 yearly files of the Fatality Analysis Reporting System and the two files of recalls. A file is downloaded only when it changed.
- **One meaning of each code for all years.** Kind of road user, vehicle, light, weather and city or country are translated with the tables of the source for each period. A pedestrian was code 3 until 1981 and is code
  5 since, 99 was an unknown age until 2008 and is an age now. Where a code cannot be translated, the value is empty.
- **The deaths of each year are counted twice:** the number that a crash states, and the people in another file. If they differ in one year, the run stops. They are the same in all 50 years.
- **Alcohol is the estimate of the NHTSA.** Fewer than half of the drivers are tested. The source gives ten draws for each crash, and the share of draws with 0.08% or more is the probability. Added up it gives the published
  numbers, such as 21,113 deaths in 1982 and 12,382 in 2023.
- **People only in groups.** The files describe each person who died. Silver and Gold have them by year, road user, age group and sex. The number of the vehicle, the zip code and convictions of the driver, and the race
  of a person are dropped before Bronze, against the usual rule that Bronze has everything, and so are all people who lived.
- **A recall is one row, its models are another table.** The source repeats the number of units on each of its rows, one for each model, year and part, so that a sum over them counts a recall up to 19,000 times.
- **Counties have the number of today,** so that they join `gld_us_counties.dim_county`.

## Alternatives
- The API of the NHTSA for crashes: covers years since 2010 only, a state at a time.
- The complaints of owners: 2 million texts of private people. Not needed now.
- Deaths per mile driven: the miles are published by another agency, as tables in documents.

## Consequences
- Only crashes with a death are in the source. It cannot tell how likely it is to die in a crash. The comment of the table says so.
- The newest year comes in the spring of the second year after it. On 2026-12-27 that is 2024.
- Speed is comparable since 2009, places since 2001, alcohol since 1982. About 0.5% of the crashes have a county that does not exist any more or was never named.
- The borders of cities moved with each census, which is part of the reason why deaths in the country went down.
- **Rollback:** go back to the version before. The schemas `brz_roads`, `slv_roads` and `gld_roads` can be deleted.
