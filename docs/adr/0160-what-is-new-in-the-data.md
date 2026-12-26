# 0160. What is new in the data

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0108 (review of metrics), ADR-0128 (list of real data), ADR-0129 (kept up to date)

## Context
More than twenty sources load real data and keep it up to date, but somebody has to ask the right question to notice that something happened. "What is new?" is the most natural question to ask an
assistant, and the hardest for a small local model: it would have to pick tables, write several queries over long histories and judge what is unusual. `review_metrics` does this for metrics that a
team defined. An installation that has just loaded public data has none.

## Decision
- A pipeline names a few **headlines**: a title, a column of a Gold table, its period and a condition that leaves one row for each period. 13 pipelines name 33 numbers to begin with.
- The platform calculates the rest, without a model: the newest value, the one before, the one a year before, whether it is the highest or lowest for more than a year, and whether the change is
  larger than 95% of the earlier ones. Prices and amounts are compared by percent, because ten dollars were a lot for gold in 1970.
- **The unusual comes first.** A record counts for more the longer the time since a value like it, and for less when records are common: public debt is at one nearly always.
- One sentence says it all, and the assistant passes it on through the tool `whats_new`. It is told not to give reasons, because the data has none.
  It gets the tool only for questions about what is new. A question with "now" or "highest" is not one: a small model answered "Which country has the highest inflation now?" from the three countries among the news.
- **Read once for each run.** The numbers of a pipeline are read when somebody first asks after a run, and kept in memory until the next run. They are read with the platform's own access, and each
  person gets only those of tables that they may read.
- **Every weekday morning.** A button on the card schedules the question "What is new in the data?" for Monday to Friday at 07:00 (ADR-0069). It is an ordinary scheduled question: the person sees its
  answer on the home page, and pauses or deletes it on the Assistant page.
- The tool is offered only when a question is about news and data is loaded, so other questions keep their shorter prompt.

## Alternatives
- Let the model look for news in the tables: slow, different each time, and wrong without anybody noticing.
- Statistical detection of outliers in every column: finds changes in definitions and gaps, and floods the page.
- Create a metric for each number: metrics belong to the team that defines them, and add up columns over time, which does not fit rates and prices.

## Consequences
- A headline that no longer fits its table is left out with a warning in the log, and the others stay. The end-to-end tests run the query of every one.
- Months and quarters are as new as their source: the period is always shown.
- **Rollback:** go back to the earlier version. Nothing is stored, and no table changes.
