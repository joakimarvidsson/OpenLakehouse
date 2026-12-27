# 0217. Refugees and asylum

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0203 (country profiles), ADR-0215 (war and organized violence)

## Context
The platform knows where wars are and not what they do to people. The UN Refugee Agency publishes who fled from which country to which since 1951, under CC BY 4.0 and without a key.

## Decision
- `domains/refugees` loads four lists: people counted, requests for asylum, decisions, and returns with resettlement. One Silver table has them together by year, origin and country of asylum. Gold has the pairs, and a row for each country and year.
- `people_fled` adds refugees, asylum seekers and others in need of protection. Without the last kind, Venezuela would nearly disappear.
- **Half a year is told.** The newest figures are of 30 June until the end of the year is published in the next June. `as_of_date` and `is_complete` say so, and the assistant points it out (ADR-0167).
- New requests for asylum are kept apart from repeated ones, appeals and reviews, which are mostly the same people. With that rule the USA has 729,105 new requests in 2024, and UNHCR published 729,100.
- The rate of protection leaves out requests that were closed without a decision, as UNHCR does, and is empty for pairs with fewer than 100 decisions.
- Two lists of other organizations in the same service are not loaded, because the licence does not cover them. The comments of the tables say what is missing: 6 million Palestine refugees whom UNRWA counts.
- The profiles of countries get two figures: people who fled from the country, and people it hosts, each for 1,000 inhabitants.

## Consequences
- Serbia and Kosovo are one place at UNHCR, and stay one under the code of Serbia.
- Counts of people cannot be added over years. The columns say so, and the assistant is told when it does it.
- 5 is by far the most frequent number in the lists, so the source seems to show most numbers from 1 to 4 as 5. Sums over many pairs are a little too high.
