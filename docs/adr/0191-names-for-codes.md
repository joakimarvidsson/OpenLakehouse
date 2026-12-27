# 0191. The assistant gets the names of the codes in a result

- Status: Accepted
- Date: 2026-12-27
- Builds on: ADR-0134 (tables say how they fit together), ADR-0190 (rows that do not say what they are about)

## Context
In a star schema the facts have codes and the dimensions have names. 52 Gold tables of facts have a code without its name. A small model often stops at the code: it needs another step to join the dimension, and each step takes
minutes on a computer without a graphics card. Some models guess what a code means, which is worse.

## Decision
- After a query of the assistant, the codes in the rows are looked up in the dimension that the table declares in its joins, and their names stand at the end of what the model reads: `14.09 = Computer Engineering`.
- The lookup is one query for each column, for at most 30 codes, with the rights of the user. Row filters, masks and the query history apply as to every other query.
- Only a column that plainly is the name is used: `name`, or one called like the dimension or its key. Without one nothing is said.
- Nothing is added when the rows have the names already, when the query joins the dimension itself, or for numbers and dates.
- The rows and the query that the user sees stay as they are.

## Alternatives
- A name in every table of facts: more storage, all tables must be rebuilt, and it does not help with the tables that people make. New pipelines do it anyway, for people who read the table.
- Telling the model to join: a further step, which small models get wrong more often than a sentence that they only have to copy.

## Consequences
- The description of the dimension and one small query more for a result with codes.
- **Rollback:** go back to the version before. Nothing is stored.
