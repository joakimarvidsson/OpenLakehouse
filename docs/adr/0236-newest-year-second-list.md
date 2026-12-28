# 0236. The newest whole year when none is named, and a query for each ranking

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0151 (does the query answer the question), ADR-0233 (both halves of a question)

## Context
"Which big cities have the longest commute, and where do most people work from home?" was asked on the real tables. The small model took 2023, asked the table for its years, saw 2025, and stayed with 2023. Then it named the cities with the most work from home, out of the ten with the longest commute. The first answer was two years old, and the second was wrong.

## Decision
- **Newest year:** when a query has one condition `year = N`, and the question names no time and does not compare, the table is asked for newer years. If there is one that is over, is marked as whole where the table marks that, and has at least half as many rows with the wanted figure, the result comes with "do not answer from this result yet" and the whole query for that year.
- **Second ranking:** when a question asks for the first in two things, and the query sorts by one and shows the other beside it with a limit, the result comes with the query that sorts by the other. If the model answers without it, it is asked for it once.

## Checked
The same question again, on the same tables: the model tried 2023, took 2025 when it was told, and ran the second query. Lake Elsinore has the longest commute (45.0 minutes), and most people work from home in Apex, North Carolina (44.9%). Before, it had named Poinciana and Brentwood.

## Consequences
- One small query more for a result with a fixed year. It helps connected apps not yet: they do not send the question.
- A question about a past year has to name it, which it does.

## Alternatives considered
- "Use the newest year" in the instructions: it is there, and the model had seen the years.
- Leave out the condition on the year: then all years stand below each other.
