# 0254. A list of the real data that writes itself

- Status: Accepted
- Date: 2026-12-28

## Context
The README said "pre-1.0, under active development", called single sign-on planned, and knew one dataset, the weather. There are 66 pipelines with real data. Whoever found the project could not see that, and the only list of them was inside the app.

## Decision
- `scripts/data_catalog.py` writes `docs/data.md` from the pipelines: title, source, number of Gold tables, dashboard and the question that each pipeline names as its example. Only the headings are kept by hand, one for each domain.
- A test fails when the file differs from what the script writes, when a domain has no heading, or when a dataset has no source or question.
- The README is short and shows pictures of dashboards with real data. A test checks its links and its number of pipelines.

## Consequences
- A new pipeline needs one more command: `uv run python scripts/data_catalog.py`, and a new domain a heading. The test says so.
- Pictures are 0.3 MB in all, and can grow old. They show no version.
- **Rollback:** documents only.

## Alternatives considered
- A list by hand: that is what went out of date.
- Counting rows in the list: they change with every load, and stand in the app.
