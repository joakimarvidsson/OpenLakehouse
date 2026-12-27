# Contributing to OpenLakehouse

Thank you for helping. OpenLakehouse is a self-hosted, fully open-source data and AI platform; every
contribution has to keep it that way. Taking part means following the [code of conduct](CODE_OF_CONDUCT.md).

## Before you start
- Read [PROGRESS.md](PROGRESS.md) (current state), [ROADMAP.md](ROADMAP.md) (what is next) and
  [ARCHITECTURE.md](ARCHITECTURE.md). Decisions and their reasons are in [DECISIONS.md](DECISIONS.md) and `docs/adr/`.
- For anything bigger than a bug fix, open an issue first so the design can be agreed before you write code.
- Report security problems privately as described in [SECURITY.md](SECURITY.md), never in a public issue.

## Development setup
Requirements: Docker Engine 24+ with Compose v2, Python 3.12+, [uv](https://docs.astral.sh/uv/) 0.11, Node 22.

```bash
uv sync                                         # Python workspace and dev tools
uv run ruff check apps domains packages tests   # lint (uv run ruff format to format)
uv run pytest apps domains packages -q -n auto --dist loadfile          # unit tests, no services needed
cd apps/web && npm ci && npm test && npm run build
./olh up && scripts/test-e2e.sh                 # end-to-end and security tests against a running stack
scripts/acceptance.sh                           # full acceptance from scratch (lite profile, about 40 minutes)
```

`AGENTS.md` has the same commands plus notes for sandboxed and proxied environments.

## Rules every change follows
1. **Tested.** Nothing counts as done without an automated test that exercises it: unit tests for logic, an e2e
   test in `tests/e2e/` for behaviour across services, a Playwright test in `tests/browser/` for UI flows.
   Security controls are tested by bypassing the UI. Never skip or disable a test to get green.
2. **Honest status.** When a capability changes, update `ACCEPTANCE.md`, `PROGRESS.md` and
   `apps/api/src/openlakehouse/capabilities.py` together. The UI shows unfinished features as *not available yet*.
3. **Open source only.** New dependencies must be under a permissive or weak-copyleft licence. AGPL, SSPL, BSL,
   ELv2 and GPL components are not bundled; `scripts/supply-chain.sh` enforces this for Python. Record notable
   licences in `docs/research/licensing.md`.
4. **Pinned.** Exact versions everywhere: `pyproject.toml` plus `uv.lock`, `package-lock.json`, full container
   image tags, GitHub Actions by release tag.
5. **Decisions recorded.** A significant design decision gets an ADR in `docs/adr/` and a row in `DECISIONS.md`.
6. **No secrets or data.** Never commit `.env*`, credentials, datasets, model artefacts or backups.
7. **Changelog.** Add user-visible changes under **Unreleased** in [CHANGELOG.md](CHANGELOG.md).

## Adding a pipeline or connector
Create a package under `domains/<name>` that depends on `openlakehouse-api`, implement an
`openlakehouse.pipelines.base.Pipeline`, register it under the `openlakehouse.pipelines` entry-point group, add it
to the uv workspace and the API Dockerfile, and add unit tests that need no services plus an e2e test.

## Pull requests
- Keep a pull request to one change, with a clear summary and the tests you ran (the template asks for both).
- CI runs lint, unit tests, web tests and the lite acceptance suite; all must pass before merge.
  Actions minutes are a budget (ADR-0042): open pull requests as drafts while iterating (only lint, unit and web
  tests run), then mark them ready for review to run acceptance once. Documentation-only changes skip acceptance;
  the arm64 image builds run only when Dockerfiles, locks, manifests, `infra/` or workflows change.
- Pull requests from forks run the same CI after a maintainer approves the first run. Workflows never use
  `pull_request_target`, keep the token read-only and pin every action to a commit SHA (ADR-0043); keep it that way.
- Commits should explain *why*. Squash merges are the default.

## Licence
By contributing you agree that your contribution is licensed under the [Apache License 2.0](LICENSE), the
project's licence (inbound = outbound).
