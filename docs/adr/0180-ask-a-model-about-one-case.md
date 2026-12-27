# 0180. A trained model can be asked about one case

- Status: Accepted
- Date: 2026-12-27

## Context
The assistant can propose to train a model, but it did not know which models exist and could not use one. A person who asked "how likely is a loan of 50,000 dollars in Texas to fail?" got an average from SQL at best. The
serving endpoint does not help either: it wants every input of the model, as JSON, and nobody knows all of them.

## Decision
- **`POST /api/ml/models/{name}/ask` takes what is known about a case.** What is not known is taken from 200 real rows of the table that the model learned from, one after another. The answer is the average, with the range
  from the 10th to the 90th percentile of these answers. Setting unknown inputs to empty would be wrong: for a model, empty has a meaning of its own.
- **It says what moved the answer.** The case is asked again without each thing that was given. The difference is what that thing changed. Beside it stand what is usual, how good the model was on rows it had not
  seen, and the result of the last check (ADR-0179).
- **It refuses what the model cannot know:** a text that the table does not have ("Texas" where it has "TX"), with the values to choose from, and a column that is no input. A number beyond all that it has seen gets a note.
- **The promoted version answers,** or the newest if none is promoted, and the answer says so.
- **Rows are read as the caller,** so row filters and masks hold. The same question gets the same answer, because the same rows are picked each time.
- **The assistant and other AI tools get two tools:** `list_trained_models` and `ask_model`. The assistant is told about them only when a model exists and the question sounds like one for a model, so other prompts do not get
  longer. The answer comes as a finished sentence, which a small model only has to pass on. It counts as table values, so it stays with the local model.
- **The Models page has a form** with one field for each input, its common values, and bars for what moved the answer.

## What it shows on real data
For a loan of 50,000 dollars in Texas a model trained on 668,000 small business loans says 17.5%, where 18.0% is usual, and between 5% and 32% depending on what is not known. With three jobs and 11% interest
it says 23.4%, of which the interest made 3.9 points. It takes 0.3 to 2 seconds, and with the foundation model TabICL 2 to 24.

## Limits
The unknown inputs come from all rows, not from those that resemble the case. Where inputs depend on each other much, such as the amount of a loan and its guaranteed part, this mixes rows that would not occur.
It describes what the model learned, not causes.

## Alternatives
- **SHAP values:** exact for trees, slow or approximate for the others, a new dependency, and they explain a row whose inputs are all known.
- **Let the language model fill in the missing inputs:** it would invent them.

## Rollback
Remove the endpoint, the form and the two tools. Nothing is stored.
