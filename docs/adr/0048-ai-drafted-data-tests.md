# 0048. AI-drafted data tests for SQL models

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0026 (SQL models), ADR-0044 (model providers), ADR-0046 (AI-drafted documentation)

## Context
SQL models (ADR-0026) run data tests after every build, but writing them is easy to skip, and a model without
tests fails silently downstream. The useful tests are predictable from the query: its grouping keys are unique and
not null, measures sit in a natural range, the result is not empty. A model can draft them, but a malformed or
invented test must never reach a build.

## Decision
- `POST /api/assistant/model-tests` (`{sql, description, tests}`, analysts and up, the same as SQL suggestions)
  sends the model the query, its description, the output column names parsed from the query (none for `SELECT *`)
  and the schemas of the lakehouse tables it reads. No rows, so cloud fallbacks see nothing beyond the catalog.
- Every suggestion goes through `transform.DataTest.parse`, the validator for saved models (types, fields, the
  expression guard), is checked against the output columns when they are known, and is de-duplicated against the
  model's current tests. Invalid ones come back under `rejected` with the reason. At most 20 of each.
- Nothing is saved. The model editor's "Suggest tests" (engineers) appends the valid suggestions to the tests field
  and says which model drafted them and what was left out; saving the model is the usual engineer action, and its
  validation runs again. Audited as `assistant.model_tests`.

## Consequences
- Tests stay ordinary model tests, run by the same build; nothing new runs at build time.
- Suggestions for `SELECT *` models cannot be checked against columns until the build, which reports a missing
  column as a failed test.

## Alternatives considered
- Profiling the result to suggest ranges and accepted values: rejected for now; it needs rows, which would rule out
  cloud fallbacks by default (see ADR-0045's local-only rule). A later step can add it for local models.
