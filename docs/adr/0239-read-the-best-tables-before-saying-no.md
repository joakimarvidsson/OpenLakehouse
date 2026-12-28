# 0239. Read the tables that fit best before saying no

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0222 (look before saying no)

## Context
Asked on the real tables what Texas is best and worst at, the small model searched, saw the table with exactly that in second place, and then read a list of states five times. It was told to answer because it went round in circles, and said that the data is not there. ADR-0222 helps only when the model did not look at all.

## Decision
When an answer says that there is no data, the assistant searches the tables with the question itself. If the model read other tables and none of the three best ones, it is shown these and answers again, with its tools, also when it went round in circles before. This happens once for a question.

A no after searches alone stands: the model saw the tables and judged them.

## Consequences
- An answer that has data and says what it lacks can cost one more reply of the model. It may repeat the answer.
- The words that count as a no are English, as before.

## Alternatives considered
- Refusing the answer: the data can really be missing.
- Showing the tables after the first repeated query: most models find the way by themselves then.
