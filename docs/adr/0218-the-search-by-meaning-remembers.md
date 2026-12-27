# 0218. The search by meaning remembers

- Status: Accepted
- Date: 2026-12-27
- Refines: ADR-0049 (semantic catalog search)

## Context
ADR-0049 kept the vectors of table descriptions in the memory of the API and expected about a second for 100 tables. With about 350 real tables and long descriptions, the embedding model needed 100 seconds for 32 tables on four CPU cores, while the chat model was loaded. After each restart the first question to the assistant waited up to 18 minutes before its first step. A pipeline that changed a description made the next question wait, too.

## Decision
- The vectors are kept in the control database, in `text_vectors`, by a hash of model and text. The text itself is not stored there, and neither are vectors of what people ask. Rows older than 180 days are removed and made again when they are needed.
- Descriptions are embedded in the background, after a start and after runs, four at a time. Questions to the assistant go first: the background waits until the chat model has been quiet for 20 seconds, for at most ten minutes.
- A search embeds up to eight new tables itself. With more, it does not wait: it puts the ranking by meaning of the tables that have a vector together with a ranking of all tables by the words of the question (reciprocal rank fusion).

## Consequences
- After a restart only the question is embedded. After an installation the search is by words for some minutes, and then by meaning.
- One migration, which adds a table. Going back drops it, and the vectors are made again.
- The database grows by 4 KB for each description.

## Alternatives considered
- pgvector: the comparison takes milliseconds for thousands of tables without it, and it would be another extension to install.
