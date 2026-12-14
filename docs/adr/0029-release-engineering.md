# 0029. Release engineering: tag-driven releases and versioned images

- Status: Accepted
- Date: 2026-12-13
- Refines: ADR-0024 (supply chain)

## Context
M8 asks for an open-source release process: a contributor guide, a code of conduct, a security policy, a release
workflow and versioned images. Until now every deployment built its images from source (`./olh up --build`), image
names were fixed to `openlakehouse/<name>:${OLH_VERSION:-dev}`, and the version (`0.1.0`) was written in ten
places with nothing keeping them in step.

## Decision
1. **Tag-driven.** Pushing `vMAJOR.MINOR.PATCH[-pre]` runs `.github/workflows/release.yml`. Nothing is published
   from branches; there is no `latest` tag and tags are never moved.
2. **One consistency check.** `scripts/release_check.py` (standard library only) fails unless every version string
   (all `pyproject.toml` files, `apps/web/package.json`, `openlakehouse.__version__`) agrees, is semantic, equals the
   tag, and `CHANGELOG.md` has a non-empty section for it. It also owns the list of released images and fails if
   it differs from the compose file. Unit tests run it in CI, so drift is caught before a tag is pushed.
3. **Gate before publish.** The workflow runs the check, lint, unit tests and `scripts/supply-chain.sh` (SBOM,
   licence policy, secret scan) before building anything. Lite acceptance already gates `main` in CI.
4. **Images.** Each image is built with BuildKit for `linux/amd64` and pushed to
   `ghcr.io/<owner>/openlakehouse/<name>:<version>` with an SBOM and `mode=max` provenance attestation and OCI
   labels (source, version, revision, licence). GHCR uses the workflow's `GITHUB_TOKEN`; no extra secret, no paid
   service. arm64 is left out until it can be built without QEMU in reasonable time.
5. **Deploy released images.** Compose image references become
   `${OLH_IMAGE_PREFIX:-openlakehouse}/<name>:${OLH_VERSION:-dev}`. With `OLH_IMAGE_PREFIX` set in `.env`,
   `./olh up` pulls instead of building. The default behaviour (build from source) is unchanged.
6. **Community files.** `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1 adopted by reference),
   a refreshed `SECURITY.md` with private advisories as the reporting channel, issue and pull request templates,
   and `CHANGELOG.md` (Keep a Changelog, SemVer). Contributions are inbound = outbound Apache-2.0; no CLA.

## Consequences
- A maintainer cuts a release with one pull request (changelog and versions) and one signed tag
  (docs/releasing.md). Supply-chain evidence ships with each release.
- New GHCR packages start private; a maintainer makes them public once.
- Image vulnerability scanning is still open (ROADMAP M6 part 2); the attached SBOMs make it possible downstream.
- The workflow cannot be exercised end to end without pushing a tag; its pieces (`release_check.py`, the image
  list, the compose references) are unit-tested and the workflow is validated as YAML in the same tests.
