# 0103. Split a metric by columns of another table

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0096 (metrics defined once)

## Context
A metric could only be split by columns of its own table. "Revenue by the customer's country" needed a SQL model that joins orders and customers
first. People ask this kind of question all the time, and a small model that writes the join itself can count rows twice without noticing.

## Decision
- A metric may have up to five **lookups**. Each names another table, the column of the metric's table that holds its key, the key column there, and
  the columns to split and filter by.
- The platform writes the join. It is a `LEFT JOIN`, so a row without a match keeps its value, under an empty name. The lookup is grouped by its
  key first, so a row of the metric's table is never counted twice, even if the lookup gets a key twice later.
- A definition is refused when a key is in the lookup more than once at that moment. Otherwise it would be chance which value is shown.
- A lookup is only read when a question splits or filters by one of its columns. The total never depends on it.
- The calculation, the condition and the time column stay columns of the metric's own table.
- To the person who asks, the assistant and connected apps, these columns are dimensions like the others. **Used by** and the check before a column
  change also follow lookups. The query runs with the reader's own access, to both tables.

## Alternatives
- Joins that are declared once between tables, as in larger semantic layers: more to learn and to keep up, before there is a need for it.
- Lookups of lookups: build a SQL model for that.

## Consequences
- Saving a metric with lookups reads the key columns of the other tables once.
- **Rollback:** revert the change. The downgrade of migration `f2a4c6e8b0d3` drops the column `lookups`; the metrics stay, without those dimensions.
