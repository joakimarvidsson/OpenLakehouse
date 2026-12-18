# 0046. AI-drafted table documentation, saved by a person

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0030 (workspace assistant), ADR-0044 (model providers)

## Context
M9 puts AI across the product, not only in a chat. Most tables have no description, which makes the catalog, search,
the SQL assistant and the agent worse: they all read column names and docs. Writing descriptions by hand is the kind
of chore people skip. A model can draft them well from names and types alone, but a wrong description that looks
authoritative is worse than none, so a person must review it.

## Decision
- **Draft**: `POST /api/assistant/describe` (`{table, environment}`, viewer and up) sends the model the table name,
  its medallion layer, column names and types, existing descriptions, the table comment and the names of upstream
  tables from recorded lineage. Never rows or column statistics, so the cloud fallbacks of ADR-0044 receive nothing
  they could not already see in the catalog. The reply (JSON) is parsed defensively: unknown columns are dropped,
  names match case-insensitively, texts are cut to 500 (column) and 1,000 (table) characters. It writes nothing and
  is audited as `assistant.describe`.
- **Save**: `PUT /api/catalog/tables/{ns}/{table}/docs` (`{comment, columns}`, data engineers and up) sets the
  table's `comment` property and column docs in one Iceberg metadata commit, with the caller's write catalog
  principal. No data files, no new snapshot. Unknown columns are refused; an empty comment removes it; unchanged
  columns are not rewritten. Audited as `catalog.docs`.
- **UI**: the table Schema tab has "Suggest descriptions" (anyone) and "Edit descriptions" (engineers). A draft opens
  as editable fields that say which model drafted it; only engineers see "Save descriptions".

## Consequences
- Descriptions are Iceberg column docs and the `comment` property, so every engine and the existing catalog search
  read them; there is no second store.
- Viewers can draft but not save, which matches who may change table metadata.
- Next steps in M9 build on this: semantic search over descriptions, and drafting data-quality checks.

## Alternatives considered
- Save the model's output directly: rejected; unreviewed text would look authoritative.
- Send sample values for better drafts: rejected for now; it would make the request carry data and rule out cloud
  fallbacks by default. Can be added later behind the local-only rule of ADR-0045.
