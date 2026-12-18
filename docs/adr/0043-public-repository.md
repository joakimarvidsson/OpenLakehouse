# 0043. Public repository and workflow hardening

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0029 (release engineering), ADR-0042 (CI minutes budget)

## Context
OpenLakehouse is Apache-2.0 software developed in a private GitHub repository. Private repositories pay for every
Actions minute beyond the plan's allowance and for GHCR storage beyond a small quota, and one acceptance run plus the
arm64 build costs about an hour and a half of runner time. GitHub-hosted standard runners are free for public
repositories, and public packages are free to store and pull. Making the repository public also lets people read the
code they deploy and pull release images without a GitHub login.

A public repository runs workflows on pull requests from forks, so the workflows must be safe to run on code
written by strangers, and the history must hold nothing that should stay private.

## Decision
- The repository is made public once the review below is done. Release images in GHCR are made public too.
- Before the switch, the whole history (every branch and pull request head) was scanned with gitleaks 8.28.0 and
  checked for personal data and machine paths. Every finding is a reviewed test fixture or a hash in
  `.secrets.baseline`; commit authors use GitHub no-reply addresses.
- Workflows stay safe for fork pull requests:
  - only `pull_request`, `push` and `workflow_dispatch` triggers; never `pull_request_target` or `workflow_run`,
    which run fork code with the base repository's secrets;
  - a read-only `GITHUB_TOKEN` by default; only the release jobs (dispatch or tag push, maintainers only) can
    write packages and releases;
  - every action is pinned to a full commit SHA with the release in a comment, so a moved or hijacked tag cannot
    change what runs;
  - `actions/checkout` runs with `persist-credentials: false`, so later steps (which run project code) find no
    token on disk;
  - event data reaches shell steps only through environment variables, never by `${{ }}` interpolation.
  `apps/api/tests/test_release.py` asserts the triggers, permissions, pins and checkout settings.
- ADR-0042's rules stay: the jobs are free on a public repository, but fast feedback still matters.

## Consequences
- Actions and package storage for this repository stop counting against the paid budget.
- Fork pull requests run CI after a maintainer approves the first run (GitHub's default for first-time
  contributors); set it to require approval for all outside contributors for stricter control.
- Pinned actions need a deliberate update: bump the SHA and its comment together.
- Native arm64 runners (`ubuntu-24.04-arm`) are free for public repositories, so the arm64 build can later move off
  QEMU (ADR-0041).
- Private vulnerability reporting must be enabled in the repository settings for SECURITY.md's process to work.
