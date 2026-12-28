# 0245. A number that no row has

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0136 (values that a table writes otherwise), ADR-0236 (the newest year)

## Context
We asked the small local model on the real tables which countries will lose the most people until 2050. It wrote a good query with `year_now = 2024`. The table has only 2026. The result was empty, and the hint said that nothing matched. The model ran the same query five times and then said that the tables do not fit together. The query was wrong in a second way: it sorted by the change from high to low, so it would have listed the countries that grow the most.

ADR-0136 looks up texts that a table writes otherwise, but not numbers and days. ADR-0236 finds a newer year only when the old one has rows.

## Decision
- **When a result is empty, the platform looks up up to three conditions with a number or a day**, each alone. If no row of the table meets one, the assistant hears what the column has: "year_now is 2026 in every row, and no row has year_now = 2024".
- **It gets the whole corrected query** when that is clear: the only value that there is, or the nearest one before.
- **A number that the user named is never changed.** The assistant is to say that there is no such data, and what there is.
- **A ranking from the wrong end is told.** When the question is about those that lose, fall or shrink the most, the query sorts a change from high to low, and all rows gain, the assistant gets the query with the other order. The same holds the other way round.

## Checked
With the model's own query on the real tables, the first hint gives the query with 2026, and the second one gives the right list. 940 tests of the assistant pass.

## Consequences
- An empty result costs up to three small queries more. They run as the user.
- Two conditions that are each met, but never together, are not explained.
- **Rollback:** revert the change. Nothing is stored.
