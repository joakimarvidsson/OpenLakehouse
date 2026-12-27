# 0220. The change of an older year is not the newest one

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0151 (does the query answer the question), ADR-0216

## Context
The small model was asked on the real tables which counties built the most new homes this year, and how that changed. It ranked them right, by the homes of 2025. For the change it then read `homes_change_pct` in the rows of 2024, and gave these figures as the change from 2024 to 2025. Miami-Dade came out as 17% fewer; it had 56% more. Every number in the answer was in a result, so the check of numbers (grounding) saw nothing wrong.

## Decision
When a query reads a change against the year before for one year only, and the table has a newer one, the result says so: between which years this change lies, and in which rows the next one stands. The columns are those whose name says that they are a change in percent and whose description says "the year before". There is no note when the question names that year.

## Consequences
- It is a note, not a refusal: the query is right, only its reading can be wrong.
- Tables by month are not covered: there the newest month is what the models ask for.

## Alternatives considered
- Naming the years in each column, such as `homes_change_pct_from_last_year`: longer names, and the metrics and dashboards of an installation use the present ones.
