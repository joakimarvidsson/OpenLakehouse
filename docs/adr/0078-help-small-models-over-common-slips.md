# 0078. Code catches the common slips of small models

- Status: Accepted
- Date: 2026-12-23
- Refines: ADR-0067 (numbers that were not looked up), ADR-0077 (queries in answers)

## Context
`bonsai-2:9b` passed 77 of 90 questions (30 cases, three wordings each, run 51205965048). Several of the 13 failures had the right
lookup and then slipped in a way that code can see:
- It ended with "Would you like me to propose it?" or told the user to call `propose_pipeline_run`.
- It wrote `fct_orders.amount` after `FROM fct_orders f`, and repeated that query although the error said to use the alias.
- It answered "1 order" for a count of 3, which is the `row_count` beside the result.
- It asked for the usage of a table that does not exist and reported that nothing uses it.

## Decision
- An answer that only offers a proposal is sent back once: propose it now if the user asked for it, else leave the offer out.
- The error for a wrong alias comes with the corrected query (parsed and rewritten with sqlglot), when only one reading is possible.
- A result with one row is also given in words, such as "order_count = 3".
- The usage of a table that does not exist says so and points to `find_tables`.
- The cron field of a scheduled question names working days.
- The `failed_run` case accepts the error from `list_failing_pipelines` too, since it is the same text. That expectation was too narrow.

## Consequences
- An unneeded offer costs one more model step. Nothing is ever done without the user's approval.
- These rules help every model and need no larger one. The offers are recognised in English only.
