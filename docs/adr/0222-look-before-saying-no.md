# 0222. Look before saying no

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0067 (numbers that were looked up), ADR-0124 (pipelines that would load what is missing)

## Context
The small model was asked on the real tables who the strongest national football teams are. It answered that it has no access to sports data and that the person should look elsewhere. It had not called a single tool; `gld_football` was loaded. The instructions tell it to call `find_tables`, and the rule about missing data tells it to say so and stop. A small model can take the second for the first.

## Decision
When an answer says that there is no data or no access, and no tool was called, the assistant calls `find_tables` with the question itself, shows the result to the model, and lets it answer again. This happens once. The search is one of the steps that the person sees.

## Consequences
- A question that no table answers costs one more reply of the model.
- The words that count as a no are English. In another language it stays as it was.

## Alternatives considered
- Searching the tables before every question: most models look by themselves, and with the words of their choice.
- Asking the model to look: one more step for the same result, and it can say no again.
