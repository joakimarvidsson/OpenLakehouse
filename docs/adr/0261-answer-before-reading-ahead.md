# 0261. The tables of an answer are read before the tables that are read ahead

- Status: Accepted
- Date: 2027-01-02
- Builds on: ADR-0030 (SQL suggestions), the reading ahead of columns in `assistant.learn_columns`

## Context
The first try of release 1.89.0 failed in one browser test: the first SQL suggestion, asked after 73 minutes of other tests in a lakehouse with about 500 tables, was not there after 5 seconds. The second try passed, and with the columns known the same suggestion takes 0.4 seconds.

For a suggestion the assistant finds the tables with the columns that it remembers, and then reads the chosen tables again, because what the model gets must be true now. When what it remembers is older than ten minutes, it also starts to read all tables again for the next question, eight at a time. The chosen tables, eight and up to three that join them, were read one after the other, each behind the requests of that reading ahead.

## Decision
1. **The tables of an answer are read at once**, each in its own thread.
2. **The reading ahead waits while a question reads**, at most 20 seconds, so that a question that hangs does not stop it for good. Requests that are on their way are not stopped.
3. **The reading ahead starts after the question has read**, not before.

## Checked
In a model of a catalog that serves a fixed number of requests at once, with 500 tables whose columns were read an hour before:

| the catalog serves | before | after |
| --- | --- | --- |
| 8 requests at once, 0.1 s each | 0.8 s | 0.2 s |
| 4 at once, 0.2 s each | 1.6 s | 0.6 s |
| 2 at once, 0.3 s each | 2.4 s | 1.2 s |

This is the delay that could be shown here. The release test was not reproduced on a real stack, so it is not proven that this was all of its wait.

## Consequences
- Up to eleven requests to the catalog at once for one question, for a moment.
- The reading ahead takes as much longer as questions read.
- **Rollback:** revert the commit; nothing is stored.

## Alternatives considered
- A longer wait in the browser test: the person in front of the page waits just as long.
- Reading all tables on a timer: many requests to the catalog in an installation that nobody asks.
