# 0256. Signs and digits in answers

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0067 (numbers that were not looked up), ADR-0169 (sums are worked out again)

## Context
"Do fewer Canadians drive into the USA than before?" On the real figures, the small model wrote a table with "2019: +1.7%". The result had -1.7556439761646336. The check of numbers looks at digits only, and found the number right.

The result also had 15 digits for each percentage. A small model on a CPU reads digits slowly, one to three at a time, and copies long ones badly.

## Decision
- A number with a plus before it, whose only match in the results is below zero, counts as wrong. The assistant is sent back once with the right value, as for a wrong sum. If it stays, the answer has a note.
- Only a plus is checked. A minus before a value above zero is often right: a column can hold how much something fell.
- Rows reach the model with 4 decimals, 2 for values of 100,000 and more, and 6 digits for values below 1. The checks, the charts and other MCP clients get the full values.

## Consequences
- "1.7% more" for a fall is not found: only the sign is.
- **Rollback:** go back to the version before. Nothing is stored.

## Alternatives considered
- Rounding in the SQL of the model: it forgets to, and then the exact value is lost for the chart too.
