# 0067. The agent flags numbers it did not look up

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0045 (workspace agent), ADR-0064 (evaluation cases)

## Context
The evaluation case `follow_up` showed the small local model answering "bob has ordered 20.0 in total" without a single
query. The real total is 5.5. A made-up number that looks like a result is the worst failure a data assistant can have.
(That run used a server with a 4,096-token context, which is too small for the agent. A user's own Ollama has the same
default, so it can happen to them.)

## Decision
- After each answer, code compares its numbers with the tool results of this turn and with the conversation
  (`grounding.py`). Rounding, percentages, thousands separators and "million" are understood. Dates, versions, names, code
  and list numbering are ignored, and so are counts up to 12 when a tool was used.
- If a number is not there, the model is told once which one, and asked to look it up, explain how it was calculated, or
  say that there is no data.
- If the next answer still has such a number, it is returned with `unverified`, and the page shows a warning above the
  steps. The warning is saved with the conversation.
- When the model stops because its context is full, the answer says so and how to give it more.
- A query result without any value (no rows, or only NULL) comes with a note to the model that nothing matched.

## Consequences
- An answer can need one more model step. Correct calculations, such as a difference, can be flagged too, and the
  warning says so.
- A wrong number that happens to occur in a result is not caught.

## Alternatives considered
- Refusing such answers: it would block correct calculations.
- Asking a second model to check: slow on a CPU, and small models are poor judges.
- Only stronger instructions: added too, but a model does not always follow them.
