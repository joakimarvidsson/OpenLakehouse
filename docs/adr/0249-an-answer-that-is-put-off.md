# 0249. An answer that is put off

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0222 (a look before a no), ADR-0239 (the tables that were not read)

## Context
We asked the small local model on the real tables how much money one needs to be in the richest 1% of the USA. It found the right schema, read the names of the groups four times, and was then told to answer from what it has. It wrote that it "would need to query the fact tables", which it "hasn't yet queried". It knew the next step and did not take it. The two earlier checks did not help: the answer does not say that there is no data, and one of the best tables had been read.

## Decision
- **An answer that says what is still to be queried is sent back once**, with the tables that a search finds for the question, and with the question itself.
- This happens only if one of the first three tables was not read. Otherwise the answer stands.
- It shares its one chance with the two earlier checks, so an answer is sent back once at most for all three.
- `fct_group` in `gld_wealth` has the amount in a column whose name says so: `minimum_to_be_in_it_usd`. Before, the model answered with the mean wealth of the group.

## Consequences
- One more pass of the model when it stops early. A good answer that says "I would need to check" costs a pass too.
- **Rollback:** revert the change. Nothing is stored.
