# 0077. A query in an answer gets its card

- Status: Accepted
- Date: 2026-12-23
- Refines: ADR-0045 (proposals), ADR-0076 (findings of the real-model runs)

## Context
Asked for a query in three wordings, `bonsai-2:9b` wrote the right one into its answer once without calling `propose_query`, so the
person had no "Open in SQL editor" button. In another wording it used a table name although the query had given that table an alias,
and repeated the failing query. Asked to refresh a table, it asked whether it should propose the run.

## Decision
- When the model proposed nothing itself, up to three `sql` blocks in its answer become query cards. Each passes the same check as a
  proposed query, planned by the engine as the user. A block that fails, or that repeats SQL from the conversation, gets no card. The
  card says "Query from the answer".
- The error for a table name used in place of its alias tells the model to write the alias.
- The instructions say that a proposal changes nothing, so the model makes it at once instead of asking.

## Consequences
- Opening a card only fills the SQL editor. Nothing runs and nothing is saved, as before.
- Unattended answers get no cards.
