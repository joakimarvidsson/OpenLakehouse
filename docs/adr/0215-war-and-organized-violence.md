# 0215. War and organized violence

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0011 (contracts), ADR-0134 (joins)

## Context
Prices, food, energy and migration follow wars, and none of the sources so far knows them. The Uppsala Conflict Data Program (UCDP) has every known event of organized violence with at least one death since 1989, with day, place and parties. It is free under CC BY 4.0 and needs no key.

## Decision
- A plugin `domains/conflicts` loads the large file with the checked events up to the end of last year, and the monthly files of this year. The page of downloads says which files are the newest.
- Events of the monthly files are marked `is_preliminary`. An event in two of them counts once, as in the newest. As soon as the large file has a year, the monthly events of that year are left out.
- Kinds of violence are in words, and each country has its ISO code. A name that is not known stops the run, because its events would be missing in every total by country.
- **Countries are those of today.** UCDP counts an event under the state of that time, so Gaza and the West Bank are Israel there, South Sudan before 2011 is Sudan, and Kosovo is Serbia. The location table has them as places of their own. `provinces.csv` says which provinces they are, and `country_at_source` keeps what UCDP says. Without this, the profile of Israel had 144 deaths for each 100,000 people in 2025, almost all of them in Gaza.
- Deaths have a best, a low and a high estimate, and all three are kept.
- **Headlines of news agencies are never stored.** They stand in the files as the source of an event, but belong to the agencies.
- Each table and the dashboard name the source and both articles to cite, as the licence and UCDP ask.

## Consequences
- On 2026-12-27: 439,198 events in 130 countries until December 2026, in 20 seconds. In 2025, 245,464 people were killed.
- Only deaths by direct violence are in it, not those by hunger or illness. The columns say so.
- An event can cover months, when only a total is known. So there is no table by month, which would put such a total in one month.
- The best estimate is careful, and in 1% of the events it is not between the low and the high one. It stays as delivered.
- The country profiles (ADR-0203) have the deaths of the last full year for each 100,000 people. A country without a known event has zero there and not an empty value.
- 9,458 deaths in Sudan before 2011 have no province and stay with Sudan, although many were in the south.
