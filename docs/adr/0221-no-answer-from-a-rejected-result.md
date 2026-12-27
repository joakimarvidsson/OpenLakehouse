# 0221. No answer from a rejected result

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0151 (does the query answer the question), ADR-0201 (the whole corrected query)

## Context
The small model was asked on the real tables which countries host the most refugees, and where they come from. Its query added the refugees of all years since 1951. The result came with "Do not answer from this result yet", the reason and the missing condition. The model sent the same query again and was told, as for any repeated call, to finish if it needs nothing else. So it answered: 165 million refugees from Afghanistan. It also gave the countries of origin as the hosts. Asked again, it took another table, in which the description of the column did not say that the same people are counted each year, and got no hint at all. In ten other areas such descriptions were missing, too.

## Decision
- When a query is sent again whose result was not to be used, and the corrected query is known, the corrected one runs in its place. The model and the steps of the answer say so.
- When it is not known, the model is told to change the query, no longer to finish.
- An answer whose last query was such a one goes back to the model once, with the reason. If it stays, the user sees a note with the reason under the answer.
- The hint about figures that must not be added up over time now has the whole corrected query, as other hints do.
- People and money that are there at one moment (population, employees, students, deposits, assets, endowment, capacity) must not be added up over the years of a table by period, also where the description does not say so. That holds for the tables of a user, too. A ratio of two sums over the same years is fine.
- A query that groups by a number and calls it by the name of a text column, such as `hosted AS country_hosting`, is told which column has the name, with the corrected query.
- The hint about a year that is not over (ADR-0167) is not given for figures of one moment, and it says how to take the newest whole year. Before, the model combined the newest year with `is_complete`, which leaves nothing.
- In the tables of refugees the country that takes people in is called `host`, not `asylum`, and the description of `origin` says that it is not the host.

## Consequences
- A wrong hint costs one more step and a note. None of the 516 queries on the dashboards gets this hint.
- The refugee tables have not been in a release yet, so nothing has to be renamed in an installation.

## Alternatives considered
- Running the corrected query at once, with the first result: the model often corrects itself, and a query that it did not write should be the exception.
- Refusing to answer: people would get nothing where the answer is right after all.
