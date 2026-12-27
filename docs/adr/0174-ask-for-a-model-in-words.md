# 0174. Ask for a model in plain words

- Status: Accepted
- Date: 2026-12-27

## Context
Since ADR-0173 the platform trains models that answer yes or no. To start one, a person has to name the columns to learn from, the date to split by and the rows, and has to know which columns are filled in only after the
answer is known. That is the part that goes wrong most often, also for experts: on the business loans, a model with the column `term_months` looks excellent and is useless.

## Decision
- The assistant gets the tool `propose_training`. The model names the table, the column with the answer and, if needed, the rows. **Our code chooses the rest from the data** (`train_plan.py`), so a small local model is enough.
- For a sample of 200,000 rows, one query measures how much of the answer each column explains **alone**. An empty value is a group of its own. Columns that explain 30% or more of a yes/no answer are left out, and the
  proposal says which and how much. For a number the limit is 95%, because a strong column is often fair there.
- Also left out: columns that differ in every row, that never change, and years, because the newest rows are of years that the model has not seen.
- The date is the first date column, unless the user or the model names one.
- `where` is written in SQL and turned into the simple conditions that the pipeline reads (`is_paid_out` becomes `is_paid_out = TRUE`). Anything else is refused with what to write.
- As always, it is a proposal: an engineer sees the parameters and the reasons, and starts the run or not. The query runs with the rights of the user, read-only, and no row value goes to the model.

## Measured
On all 2.2 million loans the query takes 3 seconds. It left out `outcome` (100%), `charged_off_usd` (99%) and `term_months` (31 to 40%), and kept the other columns. The next strongest is the lender with 7%.

The model trained on what it chose reaches an AUC of 0.67 on 810,000 loans, the one with columns picked by hand 0.66 (ADR-0173).

## Alternatives
- Let the language model pick the columns from their descriptions: it did not know about `term_months`, and nobody would have without the data. What the descriptions say still counts, through `leave_out`.
- Remove such columns while training: the person would not see it. Here it is part of the proposal, and the run warns once more (ADR-0173).

## Consequences
- A column can be known too late and still explain little, such as `is_resold` (0.2%). It does no harm to the measured result, but it should be left out by name.
- A fair column that explains more than 30% is left out too. The reason names it, and the parameters can be changed before the start.
- **Rollback:** go back to the version before. Nothing is stored.
