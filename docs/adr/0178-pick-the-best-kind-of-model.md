# 0178. The platform picks the kind of model

- Status: Accepted
- Date: 2026-12-27

## Context
`train_tabular` has seven model families (ADR-0177). Which one fits depends on the table, and most people cannot tell. They got LightGBM, which with a thousand rows is often worse than simpler models. Trying the
families by hand and taking the one with the best test result makes that result too good: the test rows then took part in the choice.

## Decision
- **`model_family=best` tries every family and trains the best.** Each learns, with its standard settings, from the first three quarters of the training periods and is measured on the last quarter, by log loss for yes/no and
  root mean square error for numbers. The gap between the two is the embargo of the run, or as much of it as few periods allow. The best is then trained on all training rows, exactly as if it had been asked for by name.
- **The test rows have no say**, so the result on them stays honest.
- **It is quick:** at most 50,000 rows to learn from and 10,000 to measure on, 5 to 30 seconds in all. TabICL takes part up to 20,000 training rows; beyond that, families that learn from all rows are better.
- **A family that cannot run is left out and named**, such as TabICL without a way to its weights.
- **Always giving the average takes part too.** When nothing beats it, the run warns that the columns may say nothing about the target.
- The comparison is stored with the model version and shown on the Models page. **The assistant proposes `best`** unless the user names a family (ADR-0174). The default of the pipeline stays `lightgbm`, so
  schedules and scripts give the same models as before.
- Found on the way: a run that failed before its first step, for example because the catalog refused the platform, stayed "running" until a restart. It is recorded as failed now, and tried again if it has retries.

## What it brings, on the real tables of the platform
Error on later rows that took no part (log loss for yes/no, root mean square error for numbers; lower is better).

| Question | 1,000 rows: chosen | LightGBM | All rows: chosen | LightGBM |
|---|---|---|---|---|
| Will this loan fail? | 0.279 (network) | **0.277** | **0.247** (TabICL) | 0.249 |
| Will this flight be late? | **0.546** (linear) | 0.581 | 0.532 (forest) | **0.530** |
| Is this bank gone in two years? | **0.233** (TabICL) | 0.301 | 0.230 (TabICL) | 0.230 |
| Will it rain or snow tomorrow? | **0.474** (TabICL) | 0.525 | 0.474 (CatBoost) | 0.474 |
| Growth of a country next year | 5.89 (TabICL) | **5.88** | 5.70 (forest) | **5.68** |
| House prices in a county next year | **7.24** (forest) | 8.30 | not measured | |
| Demand at an auction of US debt | **0.270** (forest) | 0.274 | not measured | |

With 1,000 rows it was better in five of seven cases, often by much, and almost equal in the other two. With 5,700 to 45,000 rows it makes no real difference. It does not always find the best family in hindsight: the years
to come can differ from the last ones.

## Alternatives
- **Search for the best settings of each family:** many times slower, and with few rows it mostly fits chance.
- **Average several models:** often a little better, but harder to explain, slower to serve and larger.
- **Several cross-validation rounds:** more stable, several times slower. One later period is closest to what the model will meet.

## Rollback
Name a family in `model_family`. Models that were trained this way are ordinary versions of their family, and older releases can load them.
