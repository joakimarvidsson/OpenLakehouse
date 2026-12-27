# 0179. Models are checked on rows that came later

- Status: Accepted
- Date: 2026-12-27

## Context
A model is measured once, when it is trained. After that new rows arrive every week and the world changes, but the platform kept showing the old result. Nobody was told that a model no longer fits.

## Decision
- **`check_model` measures a registered model on the rows of its feature table that are newer than its test rows**, so on nothing that had a part in its making. At most 20,000 of them, drawn at random.
- **The measure is the lead over always giving the average of the same rows:** the share of that error which the model avoids. A plain error cannot be compared over time, because a year with more failures is harder to
  predict than a quiet one. A model that lost half of its lead, or five points of it, is `worse`.
- **It says what changed.** The share of yes that it expected and the one that came, and whether it still puts the rows in the right order. A model with the right order and wrong probabilities can still pick
  the riskiest rows, but its numbers must not be used.
- **Inputs are compared with the rows it learned from** by the population stability index, for numbers, text and empty values. That works before any answer is known, which for loans takes years.
- **Champion against challenger on the same rows,** which neither was trained on. A difference under 1% counts as chance.
- **It never trains or promotes.** It writes to `gld_ml.model_checks` and `gld_ml.model_check_columns`, marks the model version, and shows the result on the Models page. A person promotes. It is a normal pipeline, so it
  can be scheduled, or run after the table changes.

## What it shows on real data
A model was trained on small business loans that were approved from 2000 to 2005, and checked on the 174,818 loans approved until the end of 2007. The check says `worse`: it expected 18% to fail, and 35% did, while it still
ordered them as well as before (AUC 0.62). Four of ten inputs had moved. A version that was trained on loans until 2006 does better on the same 20,000 loans, and the check says to promote it. It takes about five seconds.

## Alternatives
- **Evidently or a similar library:** many more tests and reports, and a large dependency. The four questions above are the ones that lead to an action.
- **Train and promote by itself:** quick, but a broken source would then replace a good model without anybody looking.
- **Measure on stored predictions:** it works only for rows that were scored, and says nothing about a challenger.

## Rollback
Do not run the pipeline. Its two tables and the mark on the model version have no effect on anything else.

## Update 2026-12-27
Home names the models whose last check says `worse` or `challenger better` among its alerts, at most a minute late. Only the version in use counts: the promoted one, else the newest.
