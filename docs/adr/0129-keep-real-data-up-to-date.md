# 0129. Real data stays up to date

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0128 (list of the real data), ADR-0065 (the assistant proposes schedules)

## Context
Real data gets old. Each source publishes at its own time: exchange rates at 16:00 Central European Time, the futures report on Friday, commodity prices once a month. The
operations guide said which schedule fits and with which parameters, so a person had to read eleven sections and type cron expressions.

## Decision
- **A pipeline names its schedule** in the new field `refresh`: a cron expression, a time zone and the parameters that load only what is recent.
- **"Keep up to date" on the list of the real data creates it**, as a normal schedule under **Schedules**, for engineers, with its entry in the audit log. "Keep all up to
  date" does so for every loaded source without a schedule.
- **It keeps the choices of the last successful run**, such as the stations of the weather or the feature set of Numerai, but no dates: those would load the same days
  again and again.
- **The assistant takes the same schedule when nobody names a time.** `propose_schedule` no longer needs a cron expression for such a pipeline. The user still decides.
- **No two sources start at the same minute**, so that a small installation loads one after the other.

## Alternatives
- Schedule a source as soon as it is loaded: it would contact a service every day without anybody having asked for that.
- One schedule for everything: it asks sources on days without new data, and one failure hides the others.

## Consequences
- A source with a schedule, also one that is paused or was made by hand, is not offered another.
- **Rollback:** revert the change. Schedules that were made stay and work without it; delete them under **Schedules**.
