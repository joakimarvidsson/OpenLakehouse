# 0093. A release passes the full acceptance run first

- Status: Accepted
- Date: 2026-12-26
- Refines: ADR-0029 (release workflow), ADR-0042 (when CI runs)

## Context
The release workflow ran the unit tests and scanned the images. The acceptance run with every engine was a separate step that a person
or an agent had to remember, and it ran on a branch, not on the released commit. Users could not see what was tested.

## Decision
- The release workflow runs `scripts/acceptance.sh` with the full profile on the released commit, before any image is pushed.
- `scripts/acceptance_report.py` turns the results into `acceptance-report.md`: the stages, every end-to-end and browser test, and what
  was skipped and why. It is attached to the GitHub release. There is no report, and so no release, when a stage is missing or a test
  failed.

## Consequences
- A release takes about 35 minutes longer. Runners are free for public repositories.
- The full run on the release branch is not needed any more. It is still useful to find a problem before the version is merged.
- The images that are published are built again after the run, from the same commit and lock files.
- **Rollback:** revert the change to the workflow.
