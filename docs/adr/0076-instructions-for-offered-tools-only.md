# 0076. The agent reads only the instructions for the tools it has

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0063 (the local model reads its instructions first), ADR-0071 (work nobody asked for)

## Context
The agent's instructions grew with every ability, and every role got all of them. A viewer's model read how to draft SQL models with
tools it was never offered. The same held for unattended work, which may not propose anything. A model on a CPU needs minutes for
the instructions, and a small model can try to call a tool that it reads about.

## Decision
- A rule that names a tool is sent only when the model is offered that tool. The names in the text decide, so there is no second
  list to maintain. Each rule covers one ability, so that it can be left out alone.
- One rule that everyone gets says to tell the user when no tool can do what they ask.
- Runs with the real model (ADR-0075) added two rules. A result that the model has seen twice is not sent a third time, and after the
  fourth identical call in one answer the model gets no tools and has to answer. Before it suggests starting a pipeline, it looks at
  the last run and says what must be fixed first.
- A test checks for every role, attended and unattended, that the instructions name only tools that are offered.

## Consequences
- With `bonsai-2:9b` on GitHub's runners, one run each: of the 26 cases that finished in both runs, 25 passed before the change and 24
  after it. That is not a measurable difference. The analyst no longer tries to start a pipeline that it has no tool for. Reading times vary too much between
  runners to show the gain.
- One of the failures showed a wrong expectation: the model declined to refresh a table because the pipeline's last run had failed on
  a missing column. `propose_refresh` now uses a healthy pipeline, and the new case `refresh_failing` expects that warning. The other
  was a query repeated ten times, which the new limit ends.
- Instructions in characters, before and after: viewer 4,069 to 2,488, analyst 2,949, unattended work about 1,920. Engineers and
  admins have every tool, so theirs stay the same length.
- Roles already had different tool lists, so this costs no reuse of what the model has read.
