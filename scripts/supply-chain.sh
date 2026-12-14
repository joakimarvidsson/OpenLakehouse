#!/usr/bin/env bash
# Supply-chain checks (ADR-0024): SBOM of the locked Python environment, licence policy, and secret scan.
# Every scanner is pinned to an exact version and run with uvx, so results do not depend on what is installed.
#
#   scripts/supply-chain.sh        # writes reports/supply-chain/*, exits non-zero on a policy failure
#
# Outputs: reports/supply-chain/sbom-python.cdx.json (CycloneDX 1.6 JSON, from .venv), licences.json (summary).
# Secret scan: detect-secrets against .secrets.baseline (reviewed findings only). Any new finding fails.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

CYCLONEDX_BOM="cyclonedx-bom==7.2.1"
DETECT_SECRETS="detect-secrets==1.5.0"  # pragma: allowlist secret — the scanner package name, not a secret
OUT="$ROOT/reports/supply-chain"
mkdir -p "$OUT"

log() { printf '\n=== [supply-chain] %s ===\n' "$*"; }

log "lockfile is in sync"
uv lock --check

log "python SBOM (locked environment, CycloneDX ${CYCLONEDX_BOM#*==})"
uv sync --frozen >/dev/null
uvx --from "$CYCLONEDX_BOM" cyclonedx-py environment .venv/bin/python \
  --output-format JSON -o "$OUT/sbom-python.cdx.json"

log "licence policy"
python3 - "$OUT/sbom-python.cdx.json" "$OUT/licences.json" <<'PY'
import json, re, sys

sbom_path, out_path = sys.argv[1], sys.argv[2]
sbom = json.load(open(sbom_path, encoding="utf-8"))

# Denied in the core dependency tree (docs/research/licensing.md): strong copyleft, source-available and
# proprietary-style licences. LGPL is allowed (dynamic linking or unmodified use) and reported, not denied.
# "BSL-1.0" is the SPDX id of the permissive Boost Software License (in torch); the Business Source License is
# BUSL-1.1 or spelled out, so a bare BSL is still denied but BSL-1.0 is not.
DENY = re.compile(r"AGPL|\bSSPL\b|Business Source|\bBUSL\b|\bBSL\b(?!-1\.0)|Elastic License|\bELv2\b|\bSSPL-1\.0\b|Commons Clause", re.I)
GPL_ONLY = re.compile(r"(?<!L)GPL", re.I)  # matches GPL but not LGPL
# Reviewed exceptions: the PyPI metadata carries a GPL classifier, but the project is dual-licensed and offers
# BSD-2-Clause and public domain. The choice is recorded here so the check stays strict for everything else.
ALLOWED = {"docutils": "dual-licensed (public domain / BSD); GPL classifier is metadata only"}

denied, lgpl, unknown, rows = [], [], [], []
for comp in sbom.get("components", []):
    name, version = comp.get("name", "?"), comp.get("version", "?")
    labels = []
    for entry in comp.get("licenses", []):
        lic = entry.get("license") or {}
        labels.append(lic.get("id") or lic.get("name") or entry.get("expression") or "")
    text = " | ".join(x for x in labels if x)
    rows.append({"name": name, "version": version, "licence": text or None})
    if not text:
        unknown.append(f"{name} {version}")
        continue
    if re.search(r"LGPL", text, re.I):
        lgpl.append(f"{name} {version}: {text}")
    if name.lower() in ALLOWED:
        continue
    if DENY.search(text) or GPL_ONLY.search(text):
        denied.append(f"{name} {version}: {text}")

json.dump({"components": len(rows), "denied": denied, "lgpl_reported": lgpl, "no_licence_in_metadata": unknown,
           "exceptions": ALLOWED, "rows": rows}, open(out_path, "w", encoding="utf-8"), indent=2)
print(f"components={len(rows)} denied={len(denied)} lgpl_reported={len(lgpl)} no_licence_in_metadata={len(unknown)}")
for line in lgpl:
    print("  LGPL (allowed, reported):", line)
for line in unknown:
    print("  no licence in metadata (review by hand):", line)
if denied:
    print("DENIED licences in the Python dependency tree:")
    for line in denied:
        print("  ", line)
    sys.exit(1)
PY

log "secret scan (detect-secrets ${DETECT_SECRETS#*==}, reviewed baseline)"
git ls-files -z | xargs -0 uvx --from "$DETECT_SECRETS" detect-secrets-hook --baseline .secrets.baseline

log "supply-chain checks passed"
