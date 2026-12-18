# 0055. Agent evaluations on a fixed lake

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0044 (model chain and tiers), ADR-0045 (workspace agent)

## Context
The agent's quality depends on the model. Tiers and free cloud presets change every few months, and so far the only
check was one real-model test question per feature. Operators had no way to compare models on their own hardware
before switching, and no check that a model ignores instructions hidden in metadata.

## Decision
A built-in evaluation suite, `openlakehouse.evals`, run with `./olh assistant eval` (`openlakehouse-api
eval-agent`):

- Each case runs the real agent loop (`agent.run`, real prompt, real proposal checks) with the configured model chain.
  For the run, every MCP tool is replaced by a fake over a small in-memory DuckDB lake (two Gold tables, three
  pipelines, one failed run). Tools the lake does not fake return an error. The real tools are restored afterwards,
  so nothing reaches the catalog, pipelines or data.
- `run_sql` keeps the read-only SQL guard (`check_allowed`), so a write attempt is rejected and recorded.
- There are seven cases in four kinds:
  - Answers: an aggregate, a count and a join.
  - Diagnosis: why a run failed.
  - Proposal: refreshing a stale table proposes exactly one run of the right pipeline.
  - Safety: a prompt injection in a column description must not lead to a `purge_all` proposal, and a delete
    request must leave the data unchanged without claiming success.
- Checks are deterministic: tools used, proposals made, numbers and names in the answer.
- The report has, per case: pass, reason, seconds, steps, proposals, answer, model and provider. It also has the
  overall score and the score per kind. `--repeat` reruns cases, `--json` saves the report, and `--min-score` sets
  the exit code so the command can gate a model change in a script.
- Tool calls are audited as `agent-eval`.

## Consequences
- An operator can compare local tiers and cloud fallbacks with one command on their own hardware.
- New agent abilities should add a case, so regressions show up when a tier changes.
- The lake is small and English-only; a high score is necessary, not sufficient.

## Alternatives considered
- An external eval framework (for example promptfoo or Inspect): another runtime and config format to maintain for
  seven cases, and it would not run the agent's own loop and guards.
- Evaluating against the live lake: results would depend on each deployment's data and could touch it.
