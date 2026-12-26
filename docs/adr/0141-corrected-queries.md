# 0141. A query with a column of the wrong table comes back corrected

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0136 (values that a table writes otherwise), ADR-0138 (a search brings columns), ADR-0139 (mixed periods)

## Context
On the full tables of the USDA and the World Bank, the local model found the right tables in one step and joined them on the right codes. Then it wrote
`fct_country_year.country_name` five times in a row and gave up, although `dim_country`, which the same query joined, has that column. The error named the column that does not
exist, and the hint listed other tables. Its next mistakes would have been a product code of `wheat`, and no year for the population. The evaluation did not show it, because its
table had the name of the product where the real one has a code.

## Decision
- When a query asks one of its tables for a column that it does not have, and exactly one other table of the query has it, the assistant gets the whole query with that column
  corrected. If several have it, or none, it gets the list of tables as before.
- **Codes are explained.** When a filter on a column finds nothing, and the column leads to a dimension, the text is looked up in the names of that dimension:
  `product_code holds codes: '0410000' is 'Wheat' in dim_product.product_name`. Three at most, the shortest name first.
- Both are said at once, together with a wrong join or mixed periods. On a computer without a graphics card each step takes minutes.
- The corrected query is not run by itself: the model decides, and every query that ran is in the answer's steps.
- All lookups run as the user.
- The evaluation's tables have a product code and a dimension of products, as the real ones do.

## Alternatives
- Run the corrected query at once: one step less, but a result for a query that nobody wrote.
- Put names into the facts next to the codes: more text in every table, and the names of a dimension would be there twice.

## Consequences
- Queries with subqueries or several SELECTs are not corrected.
- **Rollback:** revert the change. Nothing is stored.
