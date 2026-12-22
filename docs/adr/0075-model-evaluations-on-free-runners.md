# 0075. Agent evaluations on free hosted runners

- Status: Accepted
- Date: 2026-12-22
- Refines: ADR-0055 (agent evaluations), ADR-0064 (three wordings), ADR-0042 (Actions minutes)

## Context
The unit tests use scripted models, so they cannot show whether a real model manages a new task. A full suite takes two hours or
more on a CPU and needed someone's machine. Several new cases had never met a real model.

## Decision
- A workflow `model-eval`, started by hand, runs the suite with a local model in Ollama on GitHub's hosted runners. The questions
  are split over parallel jobs (`eval-agent --shard I/N`) and merged into one report.
- It needs no platform services: the cases use an in-memory lake, and `scripts/model_eval.py` keeps the settings and the audit log
  in SQLite. The workflow has no secrets and only reads the repository.
- A low score does not fail the run, because models vary between runs. A run in which no model answered does fail.
- A pull request that changes the workflow or its script runs one case, so that the workflow itself is tested.
- The explanation of failed runs (ADR-0071) is a case too, with the same prompt and restrictions as in production.

## Consequences
- Hosted runners are free for public repositories only. A private fork pays with its Actions minutes.
- A runner has 16 GB RAM, so the medium and large tiers still need a larger machine.
- It is not a gate for merging. `PROGRESS.md` records the results.
