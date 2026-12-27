# 0223. The column with the whole value comes first

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0136 and ADR-0151 (hints when a filter finds nothing)

## Context
The small model was asked which private foundations have the most money. It filtered on `kind = 'private foundation'`, which finds nothing: this value is in the column `charity_type`. The hint looked in `kind` first, found "Private foundation as a trust" there, and named that. The model took it and listed small trusts instead of the Lilly Endowment and the Gates Foundation.

## Decision
When the column of a filter has only values that contain the text, and another text column of the same table has a value that is the text and nothing else, the hint names that other column. A value that differs only in upper and lower case stays with its own column. Similar values are listed with the shortest first.

## Consequences
One more small query on the table, only when a filter found nothing.

## Alternatives considered
Naming both: a small model takes the first.
