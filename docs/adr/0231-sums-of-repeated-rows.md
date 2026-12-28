# 0231. Sums that count a row many times

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0134 (joins that do not fit), ADR-0139 (rows of every year at once)

## Context
The small model was asked on the real tables which state is the most dangerous for drivers. The table of road deaths had only the codes of the states, so it joined others: one of states for the name, and one of counties for the population. A state has up to 254 counties, so each death was counted up to 254 times. It answered that 1,177,188 people had died in Georgia. The query ran without an error, and nothing in the result shows the mistake. It is one of the most common ones in SQL, also among people.

## Decision
- When a query adds up a column of one table and joins others, each of them is asked for the most rows that it has for one value of the columns it is joined by. More than one means that rows are repeated. That is a fact about the data and no guess, so the result comes with "do not use this result", the reason and a way out.
- Conditions on the joined table count, so a join to one year of a table with many is right. So is a sum for each county.
- It stands with the other notes on joins, so it reaches the assistant and all apps that are connected by MCP. The tables are asked as the user.
- What is not certain is left alone: ranges in a join, a sum with columns of both tables, a ratio whose two sides are repeated alike, joins to subqueries.
- Road deaths by state have the name of the state, its population and the deaths for each 100,000 people, and road deaths by year the last two. So the usual question needs no join. The people come from `gld_us_counties.fct_state_year`; when that is not there, these columns stay empty and the run says so.

## Consequences
- A sum over joined tables costs one more small query for each table. It reads only the columns of the join.
- All 528 queries of the dashboard templates were checked on the real tables, and none gets the note.
- Counts and averages over repeated rows are not checked: they are often meant.

## Alternatives considered
- Declaring which columns are unique in each table: right for our own tables only, and the data can be asked.
- Refusing such a query: a person or an app can have a reason for it.
