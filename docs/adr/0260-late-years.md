# 0260. A year that a source publishes late

- Status: Accepted
- Date: 2027-01-01
- Changes: the rule of `moves_medallion` (ADR-0186) and `vulnerabilities_medallion` for files by year

## Context
On 1 January 2027 the full acceptance failed, although no code had changed. Two pipelines ask a source for one file for each year up to the current one. `vulnerabilities_medallion` stopped when the file of the new year was not there, and `moves_medallion` stopped when a year older than three years was not there. The recordings of the sources that the tests of a release use end before these years: a recording does not grow with the calendar, so these rules failed every release from a fixed day on. And the rule was wrong for the real source too: on that day the IRS had the moves of 2024 and not yet the incomes by county of 2024, so every installation would have failed to load moves, with all older years.

## Decision
1. **Years that lack at the end are a warning.** The run loads what is there and records a failed check with `warn_only` ("the incomes of 2024 are published", "the file of 2027 is there"), which the run, the table and the quality page show. Moves and incomes of the IRS come on different days and are judged apart.
2. **A hole is an error.** When a year is not there and a later one is, the source is broken or its names changed: the run stops before it writes that later year.
3. **A source without any year is an error**, as before: a wrong address must not look like a late year.
4. A test that depends on the day of the year says so: the yearly goal in `test_29_metrics.py` expects "too early to say" on 1 January and "reached" on the other days.

## Consequences
- A late year no longer stops a run; who needs to know looks at the failed check.
- Only these two failed on 1 January 2027. Other pipelines that read files by year were not examined for the same rule.
- **Rollback:** revert the commit. The tables do not change.

## Alternatives considered
- New recordings each January: the release tests would still fail on 1 January of each year until someone records.
- A fixed clock for the acceptance stack: every pipeline and the API would need one, and the tests would no longer run as an installation does.
