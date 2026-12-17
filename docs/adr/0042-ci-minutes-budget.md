# 0042. CI minutes are a budget

- Status: Accepted
- Date: 2026-12-17
- Refines: ADR-0029 (release engineering), ADR-0041 (arm64 images)

## Context
The project runs on GitHub-hosted runners with a monthly Actions allowance, and in December 2026 it was used up.
Most minutes went to two heavy jobs that ran on every push to a pull request and again after merging: the
acceptance run (a fresh deploy of the whole stack, ~45 minutes, ~75 for the full profile) and the arm64 build of
every image under QEMU (~60 minutes). Many of those runs tested commits that were superseded minutes later, changes
that only touched documentation, or (arm64) changes that cannot affect how an image builds.

## Decision
1. **Fast jobs always run**: `python` (lint, unit tests, supply-chain and release checks) and `web`, with timeouts.
2. **Heavy jobs run once per change that needs them.** A small `changes` job decides, with `scripts/ci_scope.py`:
   - draft pull requests run no heavy job; marking a pull request ready for review runs them;
   - `acceptance` is skipped when a pull request changes only documentation (`docs/`, `*.md`);
   - `arm64-images` runs only when an image's build inputs change: Dockerfiles, `.dockerignore`, locks, package
     manifests, `infra/`, the workflows or `scripts/release_check.py`.
3. **The squash-merge push to main runs only the fast jobs**: it repeats the tree the pull request tested.
   (Same idea as the earlier pull request #14, folded in here.)
4. **By hand**: `workflow_dispatch` runs acceptance (lite or full) and, with `arm64: true`, the arm64 builds.
   Run the full profile before a release (docs/releasing.md); the release workflow always builds both platforms.
5. Superseded runs of the same ref are still cancelled (`concurrency`, `cancel-in-progress`).

## Alternatives considered
- **Path filters on the `pull_request` trigger**: would skip the required fast jobs as well, and cannot express
  "documentation only".
- **Nightly acceptance on main instead of per pull request**: cheaper still, but failures would land on main first.

## Consequences
- If main moves between a pull request's acceptance run and its merge, the combined tree is not acceptance-tested
  automatically; the next pull request's run, or a manual dispatch, covers it.
- Code changes that only break on arm64 are caught at release time (the release workflow builds both platforms), or
  by dispatching with `arm64: true`. Application code is architecture-neutral Python and TypeScript, so this is rare.
