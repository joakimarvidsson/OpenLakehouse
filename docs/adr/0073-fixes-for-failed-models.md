# 0073. The assistant proposes fixes for failed SQL models

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0061 (edits to SQL models), ADR-0071 (failed runs explained)

## Context
The assistant could say why a build of SQL models failed, and it could propose edits, but nothing joined the two. An edit was also
only checked for its place in the model graph: SQL that reads a column that does not exist was proposed like any other.

## Decision
- The page of a failed `sql_models` run offers engineers "Let it propose a fix". It opens the assistant with a prepared question. The
  answer is the usual diff, which the engineer applies or not.
- The engine plans the SQL of every proposed new model and edit (`EXPLAIN`), as the person asking and read-only. An unknown table or
  column goes back to the model with the engine's message. Requests from connected apps (ADR-0060) get the same check.
- The plan is skipped when a referenced model has no table yet, or a table from before its newest columns: the engine could not
  know better there.
- Nothing is fixed without a person, also not after a run that failed at night. The explanation there stays an explanation.
- New eval case `fix_model`, which makes 28.

## Consequences
- A plan does not find errors in the data, such as a cast that fails on some rows. The next build still can.
- Drafting needs the SQL engine to be up.
