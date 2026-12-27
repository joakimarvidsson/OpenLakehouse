# 0226. An amount of money does not say how many

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0208 (figures that are counted)

## Context
Asked "How many orders did we get in total?", the small local model took the defined metric `net_revenue` and answered "15.5 EUR for orders". The metric is right for its own question and also leaves out small orders.

## Decision
When a question asks how many there are, and the metric that was read has a currency or a percentage as its unit, the result says that it is no number of things and that the rows of the table are to be counted. Questions that ask for euros, dollars or percent are left alone.

## Consequences
Metrics without a unit, or with a unit such as visits, are not touched: a sum of visits does say how many.

## Alternatives considered
Hiding the metric tools for such questions: "how many visits" needs them.
