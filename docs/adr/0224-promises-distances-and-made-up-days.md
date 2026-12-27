# 0224. Follow up on promises, explain distance_km, and check where a period begins

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0081 (offers), ADR-0185 (distances) and ADR-0205 (the last year in the data)

## Context
The evaluation of 1.67.0 with the small local model showed three ways to fail that no hint covered:

- Asked to undo a change to a SQL model, it read the history and ended with "I'll propose a model edit", without a proposal.
- Asked for the nearest air quality station, it used `distance_km` as if it were a column, five times, and then said that the data has no distances.
- Asked for the last 12 months, it took 12 months off a day that it had made up. The result covered almost two years, so the states had raised far more money than they did.

## Decision
- An answer that says it will propose something counts as an offer. If there is no proposal, the model is told once to make it.
- A query that uses `distance_km` as a column fails with the right call in the message, with the names of the two tables of that query. The message also says not to join on the name of the city.
- A period that begins much earlier than the question asks (over 1.2 times the period, and three days) gets the same corrected query as one that is too short. It is left alone when the question compares or asks for a change, when the query has a second condition on the day, and when the table has days in the future.

## Consequences
The three rules cost nothing when they do not apply. The query for the last day of the table ran already.

## Alternatives considered
Writing all three into the instructions: every question would then read them, and small models follow a message about their own mistake better.
