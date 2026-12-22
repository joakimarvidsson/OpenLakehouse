# 0072. Failing pipelines in one list

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0066 (data quality issues), ADR-0071 (failed runs explained)

## Context
The home page warned about failed runs among the last ten runs. A pipeline that had since succeeded was still listed, one that
failed yesterday could already be gone, and the explanations of ADR-0071 were only on the page of each run.

## Decision
- `GET /pipelines/failing` lists the pipelines whose latest finished run failed, per environment, newest first: the run, its error,
  since when, how many runs failed in a row, and the explanation if there is one. Cancelled runs do not count.
- Pipelines that have not finished a run for 30 days are left out (`days` changes this). At most 100 are returned.
- The home page has a Failing pipelines card. The `alerts` of `GET /overview` keep their format, and their failed runs now
  come from this list (at most ten); the home page shows those only in the card.
- The MCP tool `list_failing_pipelines` returns the same for viewers and above, and the workspace agent uses it when asked what is
  broken. New eval case `broken`, which makes 27.

## Consequences
- A run that failed only because someone typed wrong parameters keeps the pipeline listed until its next success.
- API clients that read `alerts` see one entry per failing pipeline instead of one per failed run among the last ten runs.
