# 0260. Governed evaluation on a disposable publication

- Accepted 2027-01-01
- Builds on ADR-0055, ADR-0099 and ADR-0100

## Context

A local reviewer needs to distinguish an executed analytical result from a generated assertion. Two independent
pitfalls appeared during testing. A source row may change while its embedding is pending, and a page listed as
retrieved can differ from the page cited by an answer.

## Decision

Publish synthetic changes to a short-lived SQLite-backed Iceberg catalog. Verify the committed snapshot through a
fresh read. Cite logical content by its stable digest because Iceberg snapshot IDs vary between runs. Expose a
fixed allowlist of statement templates using the current MCP SQL role threshold and read guard. This command is a
local test fixture. Production authentication remains on the API and MCP endpoints.

For search, match each embedding against the same input fingerprint used by the index writer, including the selected
columns and model. Ties break by row key. The workspace distinguishes direct quotes from other passages read.
Score page claims before the workspace-added footer. Keep reports with different grading protocols separate.

## Tradeoffs and rollback

Checking freshness at read time adds work and may reduce recall until the next index run. It avoids introducing a
second store or returning relevance scores for different text. A lexical quotation match cannot prove entailment.
The demo does not exercise distributed commits, Polaris, S3 or network isolation. No schema migration is needed.
Revert the relevant application changes to roll back. Keep existing results under their original protocol.
