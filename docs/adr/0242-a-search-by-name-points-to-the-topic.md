# 0242. A search by name points to the topic

- Status: Accepted
- Date: 2026-12-28
- Builds on: ADR-0049 (search by meaning), ADR-0229 (search by words), ADR-0239 (read the best tables before saying no)

## Context
There are two searches for the assistant and for connected apps: `find_tables` finds tables by what they are about, and `search_catalog` finds names that contain the text. We asked the small local model which countries lose the most people until 2050. It called `search_catalog` with "population forecast 2050", "projection population", "demographic" and "UNDP population projection". No name contains any of these, so it got four empty lists, and it said that there is no forecast. `gld_population.fct_area` has it.

## Decision
When no name, column or description contains the text, `search_catalog` adds `tables_on_this`: the three tables that `find_tables` puts first. `hits` stays empty, so a program that counts hits works as before. If the search by meaning fails, the answer is the empty list, as before.

## Checked
With tables of 40 sources loaded, "population forecast 2050" gives no hit, and `gld_population.fct_area` is the first of `tables_on_this`.

## Consequences
- A search for a name that does not exist takes as long as `find_tables`.
- **Rollback:** go back to the version before. No data changes.

## Alternatives considered
- Only one search: a search by name is the right one for "which tables have the column customer_id".
- To tell the model in the prompt which search to use: the prompt says so already.
