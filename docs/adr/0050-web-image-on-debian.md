# 0050. Web image on Debian instead of Alpine

- Status: Accepted
- Date: 2026-12-18
- Refines: ADR-0037 (vulnerability scanning), ADR-0041 (multi-platform images)

## Context
The release scans every image for both platforms and stops on a fixable high or critical vulnerability (ADR-0037).
On 2026-12-18 Alpine 3.24 published busybox 1.37.0-r35 (four high CVEs fixed) for x86_64, but its aarch64
repository still served r32 more than six hours later, so the arm64 web image could not pass and no release could be
published. The web image was the only OpenLakehouse image on Alpine; the others are Debian-based.

## Decision
The web runtime stage uses `nginxinc/nginx-unprivileged:1.31.7-trixie` (Debian 13) and `apt-get upgrade`, like the
other images. The build CA secret is added to the system store only for that step and removed afterwards. Health
checks use curl (the Debian image has no wget). The build stage stays on `node:...-alpine` because it only produces
static files and never ships.

## Consequences
- Debian ships security updates for amd64 and arm64 together, so one architecture no longer blocks a release.
- The image is larger (about 300 MB against about 80 MB) and Grype reports more unfixed findings, which do not gate
  (ADR-0037); verified locally: `scripts/vuln_scan.py images web=...` passes on the new amd64 image.
- One base distribution for all images makes patching uniform.

## Alternatives considered
- Wait for Alpine's arm64 builders: no date, and it can recur.
- Accept the CVEs as exceptions: rejected; they are real and fixed upstream.
- Mix in Alpine edge packages: unsupported by Alpine, and drags a newer musl into a stable image.
