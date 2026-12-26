# 0113. Checked answers

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0045 (workspace agent), ADR-0049 (local embeddings), ADR-0110 (restricted schemas)

## Context
What "active customer" means is in somebody's head and not in the catalog. The assistant guesses, and each time it may guess differently. A metric
settles this for one number over time. Many questions are not of that kind: a list, a join, a rule with an exception.

## Decision
- An engineer confirms that a saved query answers a question, under **Saved** in the SQL editor or with one click under an answer of the assistant.
  The query must be a SELECT that the engine can plan.
- When somebody asks something close to it, the assistant gets the question and the query in its instructions (two at most). It runs the query as it is,
  or changes only the period, group or filter that was asked for.
- Close means that at least half of the words are the same or, with a local embedding model, that the meaning is near. No other model call is needed.
- The answer says who checked the query, only if exactly that query was run. This is compared by the platform and not claimed by the model.
- New SQL in the saved query takes the confirmation away. A query on a restricted schema cannot be confirmed, and one whose schema is restricted later
  is no longer used.
- The Saved panel shows an engineer which confirmed queries do not work any more, for example since a column was renamed.
- Connected apps get them with the tool `find_checked_queries`.

## Alternatives
- Learning from every answer that a user likes. One wrong like would then spread to everybody, and nobody would know where an answer came from.
- Fine-tuning a model on the queries. It takes a GPU and has to be repeated for each new model.

## Consequences
- The query runs with the rights of the person who asks. The question and the text of the query can be seen by every analyst, as saved queries always
  could.
- **Rollback:** revert the change. The downgrade of migration `e4a6c8d0f2b3` drops three columns: the saved queries stay, the confirmations are lost.
