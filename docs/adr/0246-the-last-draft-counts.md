# 0246. The last draft counts

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0059 (drafted dashboards), ADR-0096 (proposed metrics)

## Context
We ran our evaluation on MiniCPM5-15B-A2.5B (Apache-2.0, 9.1 GB, 2.5B weights active). It answered 52 of 58 questions right, with a median of 185 seconds a question on four CPU cores. `bonsai-2:9b`, the default, needs 575. The other nine questions belong to a part that ended early, because the model server stopped answering.

Four of the six misses were not wrong thinking:

- It drafted the same dashboard three times, each a little better, and the same with a notebook. The user would have seen three cards.
- It filled every field of a metric: "none" as the filter, "none" as the time column, and a goal of 0. Each was refused, until it gave up.
- Asked for data that a pipeline would load, it found the pipeline, said that it has never run, and did not propose to run it. ADR-0124 covers this, but not when the model also looked at the list of pipelines.

## Decision
- **Of several drafts of one thing in an answer, the last one counts.** This holds for dashboards, notebooks, SQL models and metrics with the same name and project. Drafts of different things stay.
- **Filler words in a proposed metric mean empty**: "none", "null", "n/a", an empty text, and "true" as a filter. A goal of 0 is no goal.
- **A run is proposed also after a look at the lists of pipelines and runs**, when the answer says that there is no data.
- The model is in `docs/ai-models.md` as an option. It is not the default: it needs three times the memory, and it was right a little less often.

## Consequences
- A user who asks for two dashboards of the same name in one question gets one. Nothing is created before the user confirms it.
- "none" as the filter in a change of a metric removes its filter. The user sees the old and the new one before saving.
- **Rollback:** revert the change. Nothing is stored.
