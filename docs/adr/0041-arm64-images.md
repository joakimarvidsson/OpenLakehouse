# 0041. arm64 images

- Status: Accepted
- Date: 2026-12-14
- Refines: ADR-0029 (release engineering)

## Context
Many self-hosting users run arm64: Apple silicon laptops (Docker Desktop runs a Linux arm64 VM), Ampere and Graviton
servers, Raspberry Pi 5 class boards. Running amd64 images under emulation there is slow (DuckDB, PyTorch and the
JVM services suffer most) or does not work at all. Every base image and every Python wheel the platform uses already
exists for linux/arm64 (the lock was checked: only Windows-only packages lack a Linux aarch64 wheel).

## Decision
1. **Every released image is multi-platform**: the release workflow builds `linux/amd64` and `linux/arm64` and
   pushes one image index per name (`ghcr.io/<owner>/openlakehouse/<name>:X.Y.Z`); Docker picks the host's platform.
2. **Each platform is scanned before publishing** (ADR-0037): the same gate applies to the arm64 image.
3. **arm64 is built under QEMU on the amd64 hosted runner** (`docker/setup-qemu-action`, binfmt image pinned),
   rather than on arm64 runners, so the project's CI needs nothing beyond the standard runners.
4. **CI builds every image for arm64 on every pull request** (`arm64-images` job) and smoke-tests the arm64 api
   image: it runs as aarch64, loads the baked DuckDB extensions and trains LightGBM, XGBoost, CatBoost and the
   PyTorch MLP.
5. Building from source on an arm64 host needs no flags: the Dockerfiles have no architecture-specific steps.

## Alternatives considered
- **Native arm64 runners**: faster builds, but not available on every plan for private repositories.
- **amd64 only, emulation on arm64 hosts**: works poorly for exactly the heavy services this platform runs.

## Consequences
- Releases take longer (emulated arm64 builds, two scans per image).
- The full profile's Marquez images (lineage UI, `marquezproject/marquez:0.51.1`) are published for amd64 only; on an
  arm64 host they need emulation (Docker Desktop has it; on Linux install `qemu-user-static`/binfmt). The lite
  profile and every other service run natively.
- The full acceptance suite runs on amd64 only; arm64 is covered by the build and the smoke test.
