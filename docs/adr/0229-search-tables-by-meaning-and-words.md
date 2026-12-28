# 0229. Search tables by meaning and by words

- Status: Accepted
- Date: 2026-12-28
- Refines: ADR-0049 (search by meaning), ADR-0218 (vectors of descriptions are kept)

## Context
The assistant finds tables with a model that turns text into vectors. When none was set, or the service had none, `find_tables` failed. Some cloud services for language models offer no such model, so the assistant knew the tables only from its overview. The words of the question were used only while vectors were still missing.

Both ways were measured on the 496 tables of a local installation with real data. Each of 48 pipelines has an example question, and the right answer is one of the Gold tables that it loads.

| Search | Right table first | Among the first five | Among the first ten |
| --- | --- | --- | --- |
| Meaning (as before) | 36 | 46 | 48 |
| Words | 33 | 43 | 45 |
| Words without filler such as "how many" or "last year" | 28 | 46 | 48 |
| Meaning + 0.2 × share of the words | **41** | **48** | **48** |

## Decision
- A table's score is its nearness in meaning plus 0.2 times the share of the question's words that it has. A rare word counts for more, and filler does not count.
- Without a model for vectors, or when it does not answer, the words do it alone. The search no longer answers with an error.
- While many vectors are missing, both rankings are merged as before.

## Consequences
- The assistant finds tables with any language model, local or cloud, without a second model.
- Weights from 0.1 to 0.3 gave nearly the same result, so the number is not a delicate one. The questions were written by the same people as the descriptions of the tables, so words may do less well for other questions.
- A question in another language than the descriptions finds nothing by words. For that the model is needed.

## Alternatives considered
- Merging the two rankings by place (reciprocal rank fusion): 38 first and 48 among five.
- A search index (BM25): more parts to keep for a few hundred short texts.
