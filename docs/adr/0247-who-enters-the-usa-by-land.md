# 0247. Who enters the USA by land

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0125 (countries), ADR-0140 (US banks, with the dimension of states)

## Context
The platform has the flights of the USA, but nothing about its land borders, where more people enter. "Do fewer Canadians come", "how many trucks come from Mexico" and "which border crossing is the busiest" are questions about trade, travel and politics. The Bureau of Transportation Statistics publishes the counts of US Customs and Border Protection each month. They are in the public domain and need no key.

## Decision
- `domains/borders` reads one table: 118 border crossings, eight measures, each month since January 1996. It asks the source with the date of the last version, and reads the table only if it changed.
- **`people` is worked out once**: people in cars, buses and trains and on foot. The source has vehicles and their passengers side by side, and a sum of all rows would count both.
- **One row for each crossing now** (`fct_port`): the last 12 months, the change, its rank and its best year. Two crossings are called Eastport, so `port` has the state in it.
- **A year that is not over is compared with the same months** of the year before and of 2019. Without that, 2026 would look like a collapse.
- `dim_port` joins the states of `gld_us_banks` and the countries of `gld_countries`, and has the place on the map.
- One crossing has no state and no place at the source. Its name says Montana, so it gets the state, and no place.
- Counts that the source does not have stay empty. They are not zero.
- Silver stops the run if a count is there twice, a month is missing, or a name is new.

## Checked
On 2026-12-28: 277,772 counts, 41,000 rows in Gold, a few seconds. In 2025 there were 182.8 million entries from Mexico and 36.6 million from Canada, 21.0% fewer than in 2024. San Ysidro in California is the busiest crossing with 33.7 million people in 12 months, Laredo in Texas has the most trucks, 2.99 million. The tests work out the same sums from the rows of the source.

## What it cannot say
- Entries are counted, not persons. Someone who crosses each day counts each day.
- Citizenship is not in the data: "from Canada" means over that border, and many are US citizens on their way home.
- Those who leave the USA are not counted, and neither are drivers of trucks.

## Consequences
- **Rollback:** go back to the version before. The schemas `brz_borders`, `slv_borders` and `gld_borders` can be deleted. Nothing else reads them.

## Alternatives considered
- Statistics Canada counts travellers with their residence, but only at its own border.
- Freight by value (TransBorder) says what is in the trucks. It can follow, and joins by the same codes of ports.
