# 0139. A query that mixes periods is noticed

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0134 (joins and wrong joins), ADR-0138 (a search brings columns)

## Context
Asked on the full tables of the USDA and the World Bank how much wheat China harvested per inhabitant in 2024, the local model joined the right tables on the right codes, and
filtered the harvest on 2024. It did not filter the population. The join gave one row for each year since 1960, the model took the first, and divided by the 667 million people of
1960. Nothing failed, and the number looked like an answer. The evaluation did not find this, because its small table had only one year.

## Decision
- A query is said to mix periods when it joins two tables that have a year, month or day column, and names no such column of one of them anywhere.
- The assistant and connected apps get this as a note with the result, as with joins over different codes. The note names the condition to add. A proposed query is held back once.
- Period columns are found by name (`year`, `market_year`, `month`, `month_end`, `trade_date`, `changed_on`). Dimensions are left out: a date in them describes the row.
- A period that is filtered, joined, sorted on or shown counts as named. So do both sides of a NATURAL join. Subqueries are looked at by themselves.
- Column names are read as the user.
- For a value per person the search also says to divide in the query, by the population of the same year, and that a tonne is 1000 kg.
- The evaluation has populations of 1960 too, before those of 2024.

## Alternatives
- Count the rows that a join multiplies: exact, but it costs a second query on every question, and the tables can be large.
- Store the key of each table with it: better, and every pipeline has the keys in its rules. It leaves out tables that people build themselves, which is where names still work.

## Consequences
- A table with a date but only one row for each key gets the note without need when its date is not named. The note asks for a condition that does no harm there.
- **Rollback:** revert the change. Nothing is stored.
