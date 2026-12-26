# Releasing OpenLakehouse

Releases are tag-driven (ADR-0029). A maintainer cuts one; everything else is automated by
`.github/workflows/release.yml`.

## Cut a release
1. Make sure `main` is green in CI (lint, unit, web and lite acceptance). The release workflow
   runs the full profile itself (ADR-0093). To find problems with it earlier, run it on the release branch: Actions → ci →
   Run workflow with `acceptance_profile: full` (or `OLH_ACC_PROFILE=full scripts/acceptance.sh` locally).
2. Pick the version with [Semantic Versioning](https://semver.org/). From 1.0, breaking changes bump the major
   version and need upgrade notes in the changelog.
3. In one pull request:
   - move the **Unreleased** entries in `CHANGELOG.md` into `## [X.Y.Z] - YYYY-MM-DD`;
   - set every version string to `X.Y.Z` (`python3 scripts/release_check.py` lists any that disagree:
     the `pyproject.toml` files, `apps/web/package.json` and `openlakehouse.__version__`), then `uv lock`
     and `npm install --package-lock-only` in `apps/web`;
   - run `python3 scripts/release_check.py --tag vX.Y.Z` until it prints OK.
4. After it merges, publish it, one of three ways:
   - **Run the release workflow by hand** (no git needed; agents use this): Actions → release → Run workflow on
     `main` with the version `X.Y.Z`, or `gh api -X POST repos/<owner>/<repo>/actions/workflows/release.yml/dispatches
     -f ref=main -f "inputs[version]=X.Y.Z"`. It refuses to run off `main` or over an existing tag, and creates the tag
     on the verified commit only after every check and image passed.
   - push a tag: `git tag -s vX.Y.Z -m "OpenLakehouse X.Y.Z" && git push origin vX.Y.Z`; or
   - in GitHub: Releases → Draft a new release → Choose a tag → type `vX.Y.Z` → Create new tag on publish, target
     `main` → Publish release. The workflow then fills in that release's notes and attaches the SBOM.

Images are stored in GHCR. Public packages are free to store and pull. If the repository is private, package
storage beyond the plan's allowance is billed (the api image is about 3.6 GB per platform), so delete old versions
you no longer deploy.

A tag with a suffix such as `v0.3.0-rc.1` is published as a pre-release.

## What the workflow does
1. **verify:** `release_check.py --tag` (tag, version strings and changelog agree), ruff, unit tests and
   `scripts/supply-chain.sh` (Python SBOM, licence policy, secret scan). Any failure stops the release before
   anything is published.
   A release that was started by hand also makes the branch `releasing/vX.Y.Z`, which keeps the commit while `main` moves on. It is removed when the
   tag exists. After a failure it stays, so that the failed jobs can run again; delete it when you give the release up.
2. **acceptance:** the full acceptance run on this commit: fresh deployment with every engine, security, browser, restart, backup
   and restore. Nothing is published when it fails.
3. **images:** builds every image listed by `release_check.py --images` for `linux/amd64` and `linux/arm64`
   (ADR-0041; arm64 under QEMU), scans each platform (ADR-0037) and pushes one multi-platform image
   `ghcr.io/<owner>/openlakehouse/<name>:X.Y.Z`, each with a BuildKit SBOM and a provenance attestation and OCI
   labels for source, version, revision and licence. Tags are never moved: there is no `latest`.
4. **release:** creates the GitHub release with the changelog section, the list of images, the Python SBOM
   (`sbom-python.cdx.json`) and the acceptance report (`acceptance-report.md`) attached.

New GHCR packages start private. Make each one public once (package settings → Change visibility → Public) so
anyone can pull it without logging in (ADR-0043).

## Deploy a published release
Check out the matching tag (the compose files and `olh` come from the repository), then add to `.env`:

```bash
OLH_IMAGE_PREFIX=ghcr.io/<owner>/openlakehouse
OLH_VERSION=X.Y.Z
```

`./olh up` then pulls the published images instead of building them; on an arm64 host (Apple silicon, Graviton,
Ampere) Docker pulls the arm64 variant. In the full profile, Marquez is amd64-only upstream and needs emulation there. Inspect an image's attestations with
`docker buildx imagetools inspect ghcr.io/<owner>/openlakehouse/api:X.Y.Z --format '{{ json .SBOM }}'`.

## Upgrading
Back up first (`./olh backup`, and keep `.env`). Check out the new tag, set `OLH_VERSION`, and run `./olh up`;
the API applies database migrations on start. Read the changelog's upgrade notes for anything manual.
