#!/usr/bin/env python3
"""Vulnerability scanning of dependencies and container images (ADR-0037). Standard library only.

    python3 scripts/vuln_scan.py deps                      # Python lock (pip-audit) and web lock (npm audit)
    python3 scripts/vuln_scan.py images NAME=REF [...]     # built images (Grype); fails on our own images
    python3 scripts/vuln_scan.py images --report-only NAME=REF [...]   # third-party images: report, never fail

Policy: a known vulnerability fails the check when a fixed version exists (Python: any severity; npm and images:
high or critical), unless `scripts/vuln-exceptions.json` lists it with a reason and a review date that has not
passed. An exception past its review date fails the check, so every accepted risk is looked at again. Vulnerabilities
with no fix are reported, not failed: there is nothing to upgrade to. Reports go to reports/supply-chain/.

Every scanner is pinned: pip-audit runs with uvx, Grype is downloaded from its GitHub release and its SHA-256 checked
against the release checksums before it runs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "supply-chain"
EXCEPTIONS = ROOT / "scripts" / "vuln-exceptions.json"

PIP_AUDIT = "pip-audit==2.10.1"
GRYPE_VERSION = "0.121.1"
# sha256 of grype_<version>_linux_<arch>.tar.gz from the release's checksums file.
GRYPE_SHA256 = {
    "amd64": "bc3ea3f9e6fd56ac781c08c6c5e614271b79f438200757f6932085c19b0a4657",
}
BLOCKING = {"high", "critical"}


# ---------------------------------------------------------------------------------------------- policy (pure)


def load_exceptions(path: Path = EXCEPTIONS) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    entries = data.get("exceptions", [])
    for e in entries:
        missing = {"id", "scope", "package", "reason", "review_by"} - set(e)
        if missing:
            raise ValueError(f"exception {e.get('id', '?')} lacks {sorted(missing)}")
        if e["scope"] not in {"python", "npm", "image"}:
            raise ValueError(f"exception {e['id']}: scope must be python, npm or image")
        dt.date.fromisoformat(e["review_by"])
    return entries


def expired(exceptions: list[dict], today: dt.date) -> list[str]:
    return [
        f"{e['scope']} {e['package']} {e['id']}: review was due {e['review_by']} ({e['reason']})"
        for e in exceptions
        if dt.date.fromisoformat(e["review_by"]) < today
    ]


def _excepted(exceptions: list[dict], scope: str, package: str, ids: set[str], image: str | None = None) -> bool:
    for e in exceptions:
        if e["scope"] != scope or e["package"].lower() != package.lower() or e["id"] not in ids:
            continue
        if image is not None and e.get("image") not in (None, image):
            continue
        return True
    return False


def evaluate_pip_audit(report: dict, exceptions: list[dict]) -> tuple[list[str], list[str]]:
    """(failures, notes) from pip-audit JSON: every vulnerability with a fix version fails unless excepted."""
    failures, notes = [], []
    for dep in report.get("dependencies", []):
        for v in dep.get("vulns", []):
            ids = {v["id"], *v.get("aliases", [])}
            line = f"{dep['name']} {dep['version']} {v['id']}"
            if _excepted(exceptions, "python", dep["name"], ids):
                notes.append(f"{line}: accepted (scripts/vuln-exceptions.json)")
            elif v.get("fix_versions"):
                failures.append(f"{line}: fixed in {', '.join(v['fix_versions'])}")
            else:
                notes.append(f"{line}: no fixed version yet")
    return failures, notes


def evaluate_npm_audit(report: dict, exceptions: list[dict]) -> tuple[list[str], list[str]]:
    """(failures, notes) from `npm audit --json` (lockfile v2+): high/critical with a fix fail unless excepted."""
    failures, notes = [], []
    for name, v in sorted(report.get("vulnerabilities", {}).items()):
        ids = {str(x.get("url", "")).rsplit("/", 1)[-1] for x in v.get("via", []) if isinstance(x, dict)}
        ids |= {str(x.get("source")) for x in v.get("via", []) if isinstance(x, dict)}
        line = f"{name} {v.get('range', '')} ({v.get('severity')}) {', '.join(sorted(i for i in ids if i))}"
        if _excepted(exceptions, "npm", name, ids):
            notes.append(f"{line}: accepted (scripts/vuln-exceptions.json)")
        elif v.get("severity") in BLOCKING and v.get("fixAvailable"):
            failures.append(f"{line}: fix available")
        else:
            notes.append(f"{line}: below the bar or no fix")
    return failures, notes


def evaluate_grype(image: str, report: dict, exceptions: list[dict]) -> tuple[list[str], list[str]]:
    """(failures, notes) from Grype JSON: high/critical with a fixed version fail unless excepted."""
    failures, notes = [], []
    seen: set[tuple[str, str, str]] = set()
    for m in report.get("matches", []):
        vuln, art = m.get("vulnerability", {}), m.get("artifact", {})
        key = (vuln.get("id", "?"), art.get("name", "?"), art.get("version", "?"))
        if key in seen:
            continue
        seen.add(key)
        severity = str(vuln.get("severity", "")).lower()
        if severity not in BLOCKING:
            continue
        ids = {vuln.get("id", "")} | {r.get("id", "") for r in m.get("relatedVulnerabilities", [])}
        fix = vuln.get("fix", {})
        line = f"{image}: {art.get('name')} {art.get('version')} ({art.get('type')}) {vuln.get('id')} [{severity}]"
        if _excepted(exceptions, "image", art.get("name", ""), ids, image):
            notes.append(f"{line}: accepted (scripts/vuln-exceptions.json)")
        elif fix.get("state") == "fixed" and fix.get("versions"):
            failures.append(f"{line}: fixed in {', '.join(fix['versions'])}")
        else:
            notes.append(f"{line}: no fixed version yet")
    return failures, notes


# -------------------------------------------------------------------------------------------- scanners (I/O)


def _run(cmd: list[str], cwd: Path = ROOT) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)  # noqa: S603 - fixed argv


def scan_python() -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        req = Path(tmp) / "requirements.txt"
        exp = _run(
            ["uv", "export", "--frozen", "--all-packages", "--all-extras", "--no-emit-workspace", "-q", "-o", str(req)]
        )
        if exp.returncode != 0:
            raise SystemExit(f"uv export failed: {exp.stderr}")
        out = Path(tmp) / "audit.json"
        res = _run(
            ["uvx", "--from", PIP_AUDIT, "pip-audit", "-r", str(req), "--require-hashes", "--disable-pip",
             "--progress-spinner", "off", "-f", "json", "-o", str(out)]
        )  # fmt: skip
        if not out.exists():
            raise SystemExit(f"pip-audit failed: {res.stderr[-2000:]}")
        return json.loads(out.read_text(encoding="utf-8"))


def scan_npm() -> dict:
    res = _run(["npm", "audit", "--json"], cwd=ROOT / "apps" / "web")
    try:
        return json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"npm audit failed: {res.stderr[-2000:]}") from exc


def grype_binary() -> Path:
    arch = {"x86_64": "amd64", "amd64": "amd64"}.get(platform.machine().lower())
    if arch not in GRYPE_SHA256:
        raise SystemExit(f"no pinned Grype checksum for {platform.machine()}")
    cache = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "openlakehouse" / f"grype-{GRYPE_VERSION}"
    binary = cache / "grype"
    if binary.exists():
        return binary
    name = f"grype_{GRYPE_VERSION}_linux_{arch}.tar.gz"
    url = f"https://github.com/anchore/grype/releases/download/v{GRYPE_VERSION}/{name}"
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / name
    with urllib.request.urlopen(url, timeout=120) as r:  # noqa: S310 - fixed https URL
        archive.write_bytes(r.read())
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    if digest != GRYPE_SHA256[arch]:
        archive.unlink()
        raise SystemExit(f"Grype archive checksum mismatch: {digest}")
    with tarfile.open(archive) as tf:
        member = tf.getmember("grype")
        tf.extract(member, cache, filter="data")
    archive.unlink()
    binary.chmod(0o755)
    return binary


def scan_image(ref: str) -> dict:
    res = _run([str(grype_binary()), ref, "-o", "json", "-q"])
    if res.returncode != 0:
        raise SystemExit(f"grype {ref} failed: {res.stderr[-2000:]}")
    return json.loads(res.stdout)


# ----------------------------------------------------------------------------------------------------- main


def _finish(failures: list[str], notes: list[str], summary: dict) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for n in notes:
        print(f"note: {n}")
    for f in failures:
        print(f"FAIL: {f}")
    summary.update({"failures": failures, "notes": notes, "ok": not failures})
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("deps")
    img = sub.add_parser("images")
    img.add_argument("--report-only", action="store_true")
    img.add_argument("images", nargs="+", metavar="NAME=REF")
    args = ap.parse_args(argv)

    exceptions = load_exceptions()
    failures = expired(exceptions, dt.date.today())
    notes: list[str] = []
    OUT.mkdir(parents=True, exist_ok=True)

    if args.cmd == "deps":
        py = scan_python()
        (OUT / "vulns-python.json").write_text(json.dumps(py, indent=1), encoding="utf-8")
        f, n = evaluate_pip_audit(py, exceptions)
        failures += f
        notes += n
        npm = scan_npm()
        (OUT / "vulns-npm.json").write_text(json.dumps(npm, indent=1), encoding="utf-8")
        f, n = evaluate_npm_audit(npm, exceptions)
        failures += f
        notes += n
        summary: dict = {"scope": "deps"}
        code = _finish(failures, notes, summary)
        (OUT / "vulns-deps-summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
        return code

    image_failures: list[str] = []
    for spec in args.images:
        name, _, ref = spec.partition("=")
        if not ref:
            raise SystemExit(f"expected NAME=REF, got {spec}")
        report = scan_image(ref)
        (OUT / f"vulns-image-{name}.json").write_text(json.dumps(report), encoding="utf-8")
        f, n = evaluate_grype(name, report, exceptions)
        image_failures += f
        notes += n
    if args.report_only:
        notes += [f"(report only) {x}" for x in image_failures]
    else:
        failures += image_failures
    summary = {"scope": "images", "report_only": args.report_only, "images": args.images}
    code = _finish(failures, notes, summary)
    tag = "third-party" if args.report_only else "own"
    (OUT / f"vulns-images-{tag}-summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return code


if __name__ == "__main__":
    sys.exit(main())
