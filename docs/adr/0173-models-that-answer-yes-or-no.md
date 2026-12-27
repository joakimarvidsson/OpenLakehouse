# 0173. Models that answer yes or no, from text and numbers

- Status: Accepted
- Date: 2026-12-27

## Context
`train_tabular` (ADR-0022) predicts a number from numbers. Most questions that people have about their data are different: will this loan fail, will this flight be late, will this customer leave? The answer is yes or
no, and what decides it is often text: the lender, the industry, the state. Until now a yes/no column was trained as a number, without a probability and with measures that do not fit, and text could not be used at all.

## Decision
- **A yes/no target gives probabilities.** With `task=auto`, a boolean target is one, and a number stays a number. A column of 0 and 1 counts as yes/no with `task=classification`. All six model families can do it.
- **Text columns can be features when they are named.** A text value is replaced by the average answer among the rows with that value, pulled towards the average of all rows as if 100 of those came with it. For a training
  row that average is taken from the other four fifths of the rows, because a rare value would otherwise carry the row's own answer. A value that training never saw counts as the average. One way for all families.
- **`where` picks the rows**, for training and for scoring, such as `program = '7a' and is_paid_out = true`. It is parsed by PyIceberg into its own expressions and never becomes SQL. Only the needed columns are read.
- **Measures that fit:** AUC, average precision, log loss, Brier score, the share of yes, the average probability, and how many of all yes are in the tenth of the rows with the highest probability.
- **What the result rests on.** After training, each column is shuffled in the test rows, and the loss is its share. If AUC is above 0.9 and one column has 40% or more of it, the run gets a warning that names the
  column, and so does the Models page. Such a column is usually filled in once the answer is known.
- **Stored like PyTorch models (ADR-0040):** one Python file of ours that needs nothing of the platform, the model in the family's own format, and the averages as JSON. Nothing is unpickled.
- A model of a number from numbers is trained, measured and stored exactly as before.

## Measured
810,000 real loans of the SBA (`gld_loans.fct_loan`, 7(a), paid out, 2003 to 2016), LightGBM, tested on the last quarter of the days with a year in between:

| Columns | AUC | Failures in the riskiest tenth |
|---|---|---|
| 14 columns that were known at the start | 0.66 | 18% |
| the same and `term_months` | 0.96 | 83%, with the warning "term_months: 95% of the result" |

The second one is useless: the SBA overwrites the term of a loan that failed (ADR-0172). The first one is the honest result: modest, because the training years include the crisis of 2008, and the years after do not.
It takes 50 seconds and 1.5 GB of memory.

Text values as the category types of LightGBM gave 0.58 on a smaller set of columns, the averages 0.60. So the simple way that all families share is not worse.

## Alternatives
- One column per text value: thousands of columns for 5,000 lenders.
- Each library's own category type: three implementations, none for the linear model, the forest and the network.
- To leave out suspicious columns automatically: a person has to say whether a column is known in time. We show it.

## Consequences
- More than two answers ("paid, late, failed") are not supported. Train one model for each.
- The probabilities follow the training years. If yes becomes rarer, they are too high; `test_mean_prediction` next to `test_base_rate` shows it.
- Dates are not used as features.
- **Rollback:** go back to the version before. Models of the new kind stay in MLflow, and the older version can load and score them only without text columns.
