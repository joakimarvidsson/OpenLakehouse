# 0099. Search rows by meaning

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0049 (search tables by meaning), ADR-0098 (AI columns), ADR-0044 (local model first)

## Context
People ask what their texts say: "did anyone complain about the delivery?" SQL finds the words that someone thought of, not the review that says
"waited three weeks". The assistant had the same limit. Tables can be found by meaning, their rows could not.

## Decision
- The pipeline `ai_columns` gets a fourth task, `embed`. It writes one vector per row, from the local embedding model, to `<table>_search`. All that
  holds for AI columns holds here: only new and changed rows, runs when the table changes, removed rows disappear, restricted schemas stay so.
- The name is fixed, so that the search finds the vectors without a registry.
- A search embeds the question and compares it with every vector in DuckDB, as the person who asks. It shows the rows as they are now, joined by key.
- Vectors miss names and rare words, so rows are ranked by the words of the question as well, where a rare word counts for more. Both ranks are
  added up (reciprocal rank fusion). The score shown is the closeness in meaning.
- The answer shows the text that was searched, and then other columns that tell the row apart, eight at most.
- Analysts can search on the Preview tab, over the API (`GET /catalog/tables/{ns}/{table}/search`) and with the tool `search_rows`, for the
  assistant and connected apps. The assistant gets that tool once a table is searchable, and its rows go to the local model only.
- Vectors of two models cannot be compared. A search only uses those of the current model, and the next run replaces the others.
- No vector index and no vector database. Comparing 100,000 vectors takes DuckDB a moment, and Iceberg stays the only store.

## Consequences
- One vector per row. A long text needs to be cut into rows first; only the first 6,000 characters of each column are read.
- The score says which row is closest, not that it answers the question. In a test with eight reviews and `qwen3-embedding:0.6b`, the right review was
  first for 3 of 5 questions and among the first three for all 5.
- Millions of rows would need an index. DuckDB's one does not work on Iceberg tables today.
- **Rollback:** revert the change and drop the `_search` tables. There is no migration.
