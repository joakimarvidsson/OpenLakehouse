# 0183. Models that choose one of several labels

- Status: Accepted
- Date: 2026-12-27

## Context
Models answered with a number (ADR-0021) or a yes/no question (ADR-0173). A text column was refused as a target, so nobody could ask which part of a car a recall is about, or how a support ticket should be sorted, without making a
yes/no column for each answer.

## Decision
- **A text target makes a model that chooses one of its values.** A number does the same with `task=categories`, for codes. The answer is the most likely label with its chance, and the chance of every other one.
- **One yes/no model for each label,** and their chances are brought to a sum of 1. So all seven families can do it, a text input has its own rate for each label (ADR-0173), and the stored file still has no pickled code.
- **Up to 20 labels with at least 20 rows each.** The rest becomes `(other)`. When the learned labels are in less than half of the rows, the run stops and says to group them first.
- **It is judged against always naming the most common label.** The run shows both, the share of each label that was found, and how often it was right when it was named. Families are compared by log loss.
- A column that tells the label is named, as for yes/no: when the model avoids more than 80% of the error of always giving the average and one column has 40% of that.
- Batch scoring writes `prediction` (the label), `probability` and `probabilities` (JSON). `check_model`, `ask_model`, the Models page and the proposals of the assistant work with labels as well.
- The assistant looks at the columns first. What a column tells about a label is measured with the tau of Goodman and Kruskal, which for two labels is the same figure as for a yes/no column.

## Alternatives
- The multi-class mode of each library: fewer models to train, but four formats of answers, no text rates for each label, and a network of its own. One model for each label does as well when each is tuned (Rifkin and Klautau, 2004).
- A language model that sorts each row (ADR-0098): needs no past rows, but costs seconds for each row and has no measured error.

## Consequences
- Training takes as long as one yes/no model for each label.
- On the real recalls (31,000 since 1966, 20 components) the best family names the right component for 23% of the newest fifth, against 16% for always the most common one: maker and kind of vehicle say little about the
  defect. The page says both figures.
- Models that exist keep working, and their tables do not change.
- **Rollback:** go back to the version before. It can not load models with labels; delete those, or leave them unused.
