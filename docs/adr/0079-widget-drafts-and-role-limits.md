# 0079. Widget drafts fill in what is obvious, and the agent knows its role's limits

- Status: Accepted
- Date: 2026-12-23
- Refines: ADR-0062 (widget changes), ADR-0076 (instructions per role), ADR-0078 (common slips)

## Context
The next full run with `bonsai-2:9b` (51221569774) still failed on these:
- A KPI draft without its value field was refused four times, although its query had one column. A bar chart was refused because `x`
  was given as a list, and the model then dropped the chart.
- Asked to add a KPI, the model named an existing widget, which would have replaced it.
- An analyst who asked to run a pipeline got table rows instead of being told that it is not possible.
- "Document this column" and "filter this model" did not lead to the matching tools.

## Decision
- A draft may leave out chart fields when the query allows one reading: the only column of a KPI, or the text and the number of a
  two-column chart. A field that is given and wrong still goes back.
- A change that leaves nothing of the old widget (title, query and chart) goes back once with the hint to add a widget instead. The
  same draft sent again is accepted.
- Viewers and analysts get one rule that says what the agent cannot do for them and that an engineer can.
- The rules for models and descriptions name more of the words that people use.

## Consequences
- The user still sees every widget before it is added or changed.
