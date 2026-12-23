# 0080. The agent knows today's date

- Status: Accepted
- Date: 2026-12-23
- Refines: ADR-0063 (the local model reads its instructions first), ADR-0075 (evaluations with a real model)

## Context
Asked to refresh a stale table, `bonsai-2:9b` twice answered that the table was up to date, because its pipeline "last ran
successfully on 2026-12-10". The instructions did not say what day it is, so no model could judge that, or say what "last month" is.

## Decision
- The instructions end with the weekday and date in UTC. They come after the rules, which stay the same from day to day, and before
  the user's saved notes.
- A last run that succeeded is no reason to hold back a refresh that the user asks for.
- The evaluations use the day of the lake's newest runs, so that a report means the same on any day.

## Consequences
- The model reads the end of its instructions again once a day. The page's warm-up (ADR-0063) covers that.
- The date is in UTC, not in the user's time zone, which the agent does not know.
