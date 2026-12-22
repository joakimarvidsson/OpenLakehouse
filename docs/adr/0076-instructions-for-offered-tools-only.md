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
- A test checks for every role, attended and unattended, that the instructions name only tools that are offered.

## Consequences
- Instructions in characters, before and after: viewer 4,069 to 2,488, analyst 2,949, unattended work about 1,920. Engineers and
  admins have every tool, so theirs stay the same length.
- Roles already had different tool lists, so this costs no reuse of what the model has read.
