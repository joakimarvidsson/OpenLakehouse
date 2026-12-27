# 0214. Descriptions of tables follow the version

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0046 (descriptions with AI), ADR-0065 (drafts of descriptions)

## Context
The assistant reads the descriptions of tables and columns, and small models need them to be exact. Many versions made them better, after a model had misread one. But a pipeline wrote them only when it made a table, so an installation that had the table kept the old text for good. It was found when a small model gave the same wrong answer after the text was changed.

## Decision
- `ensure_table` changes the description of a column or a table to that of the pipeline, unless a person has changed it.
- The table property `olh.described` has a hash of each text that a pipeline wrote. When the text of today has another hash, a person wrote it or took it away, and it stays.
- A table from before this has no such property. For columns, the first schema of the table tells what the pipeline wrote, because Iceberg keeps all schemas. The comment of a table has no such history, so it follows only from the first run on where it was the same as that of the pipeline.

## Consequences
- After an update, the next run of a pipeline brings the new texts. Rows and snapshots do not change.
- A comment of a table that this very version changed stays old where the table is from before. Descriptions of columns do not have this gap.
- To take the text of the pipeline again after an edit, enter it by hand. To go back to an older version is safe: it does not know the property and leaves the texts alone.
