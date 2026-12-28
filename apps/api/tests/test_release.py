"""Release engineering (ADR-0029): scripts/release_check.py and .github/workflows/release.yml."""

import importlib.util
import re
import shutil
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


def _load():
    spec = importlib.util.spec_from_file_location("release_check", ROOT / "scripts/release_check.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["release_check"] = mod
    spec.loader.exec_module(mod)
    return mod


rc = _load()


def test_tree_is_consistent():
    assert rc.check() == []
    versions = rc.versions()
    assert "apps/api/pyproject.toml" in versions and "apps/web/package.json" in versions
    assert "apps/api/src/openlakehouse/__init__.py" in versions
    assert len(set(versions.values())) == 1
    from openlakehouse import __version__

    assert set(versions.values()) == {__version__}


@pytest.fixture
def tree(tmp_path):
    """A copy of just the files release_check reads, to break on purpose."""
    for rel in [
        "pyproject.toml",
        "CHANGELOG.md",
        rc.COMPOSE_FILE,
        "apps/web/package.json",
        "apps/api/src/openlakehouse/__init__.py",
        *[str(p.relative_to(ROOT)) for p in ROOT.glob("*/*/pyproject.toml")],
    ]:
        dst = tmp_path / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, dst)
    for context, dockerfile in rc.IMAGES.values():
        (tmp_path / context).mkdir(parents=True, exist_ok=True)
        (tmp_path / dockerfile).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / dockerfile).write_text("FROM scratch\n")
    return tmp_path


def _version(root):
    return sorted(set(rc.versions(root).values()))[0]


def test_mismatches_are_reported(tree):
    v = _version(tree)
    assert rc.check(root=tree) == []
    # The tag must equal the version, and CHANGELOG must have a section for it.
    probs = rc.check(tag="v99.0.0", root=tree)
    assert any("does not match" in p for p in probs)
    ch = tree / "CHANGELOG.md"
    ch.write_text(f"# Changelog\n\n## [Unreleased]\n\n## [{v}] - 2026-12-13\n\n### Added\n- x\n")
    assert rc.check(tag=f"v{v}", root=tree) == []
    assert rc.changelog_section(v, root=tree).endswith("- x")
    ch.write_text(f"# Changelog\n\n## [{v}] - 2026-12-13\n\n## [0.0.1]\n- y\n")
    assert any("no non-empty" in p for p in rc.check(tag=f"v{v}", root=tree))
    # The section that a release publishes would be the empty one (as for 1.84.0 and 1.85.0, found before a release).
    ch.write_text(f"## [{v}]\n\n## [{v}]\n\n- x\n")
    assert any(f"more than one section for {v}" in p for p in rc.check(root=tree))
    ch.write_text(f"## [{v}]\n- x\n")
    # One stray version string is enough to refuse.
    pkg = tree / "apps/web/package.json"
    pkg.write_text(pkg.read_text().replace(f'"version": "{v}"', '"version": "9.9.9"', 1))
    assert any("versions disagree" in p and "apps/web/package.json=9.9.9" in p for p in rc.check(root=tree))


def test_non_semver_is_refused(tree):
    v = _version(tree)
    for p in rc.versions(tree):
        f = tree / p
        f.write_text(f.read_text().replace(v, "1.0", 1))
    assert any("not semantic" in p for p in rc.check(root=tree))


def test_compose_images_are_prefixable_and_released(tree):
    refs = rc.compose_images()
    assert refs, "the compose file names no OpenLakehouse images"
    assert {rc.OWN_IMAGE_REF.match(r).group(1) for r in refs} == set(rc.IMAGES)
    compose = tree / rc.COMPOSE_FILE
    text = compose.read_text()
    compose.write_text(text.replace("${OLH_IMAGE_PREFIX:-openlakehouse}/web:", "openlakehouse/web:", 1))
    assert any("web" in p and "must be" in p for p in rc.check(root=tree))
    compose.write_text(text.replace("/spark:${OLH_VERSION:-dev}", "/spark2:${OLH_VERSION:-dev}"))
    assert any("differ from compose images" in p for p in rc.check(root=tree))


def test_cli(capsys):
    assert rc.main(["--images"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert [ln.split()[0] for ln in lines] == list(rc.IMAGES)
    assert rc.main([]) == 0
    assert rc.main(["--tag", "v0.0.0-not-this"]) == 1
    capsys.readouterr()
    version = sorted(set(rc.versions().values()))[0]
    assert rc.main(["--notes", version]) == 0
    assert capsys.readouterr().out.strip() == rc.changelog_section(version).strip()


def test_release_workflow_gates_and_permissions():
    wf = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    on = wf.get("on", wf.get(True))  # YAML 1.1 reads the key `on` as True
    assert set(on) == {"push", "workflow_dispatch"} and set(on["push"]) == {"tags"}
    assert all(t.startswith("v") for t in on["push"]["tags"])
    # Run by hand: only from main, never over an existing tag, and the tag is created last, on the built commit.
    assert on["workflow_dispatch"]["inputs"]["version"]["required"] is True
    assert wf["permissions"] == {"contents": "read"}
    jobs = wf["jobs"]
    verify = " ".join(s.get("run", "") for s in jobs["verify"]["steps"])
    for gate in ("release_check.py --tag", "ruff check", "pytest", "supply-chain.sh"):
        assert gate in verify
    # Nothing is published that did not pass the full acceptance run on this commit (ADR-0093).
    assert jobs["acceptance"]["needs"] == "verify" and "continue-on-error" not in jobs["acceptance"]
    accept = " ".join(s.get("run", "") for s in jobs["acceptance"]["steps"])
    assert "scripts/acceptance.sh" in accept and "scripts/acceptance_report.py" in accept
    assert any(s.get("env", {}).get("OLH_ACC_PROFILE") == "full" for s in jobs["acceptance"]["steps"])
    assert set(jobs["images"]["needs"]) == {"verify", "acceptance"}
    assert jobs["images"]["permissions"] == {"contents": "read", "packages": "write"}
    build = " ".join(s.get("run", "") for s in jobs["images"]["steps"])
    assert "release_check.py --images" in build
    assert "--sbom=true" in build and "--provenance=mode=max" in build and "--push" in build
    assert ":latest" not in build
    # Multi-platform (ADR-0041): one image per name for amd64 and arm64, each platform scanned before the push.
    assert "--platform linux/amd64,linux/arm64" in build and "for platform in linux/amd64 linux/arm64" in build
    qemu = [st for st in jobs["images"]["steps"] if st.get("uses", "").startswith("docker/setup-qemu-action@")]
    assert qemu and qemu[0]["with"]["platforms"] == "arm64" and ":latest" not in qemu[0]["with"]["image"]
    assert set(jobs["release"]["needs"]) == {"verify", "keep", "acceptance", "images"}
    publish = " ".join(s.get("run", "") for s in jobs["release"]["steps"])
    assert publish.count("acceptance/acceptance-report.md") == 3  # each way to publish attaches it
    assert jobs["release"]["permissions"] == {"contents": "write"}


def test_release_by_hand_tags_the_verified_commit_last():
    wf = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())
    jobs = wf["jobs"]
    verify = next(s["run"] for s in jobs["verify"]["steps"] if s.get("id") == "version")
    assert "refs/heads/main" in verify and "already exists" in verify and "release_check.py --tag" in verify
    publish = " ".join(s.get("run", "") for s in jobs["release"]["steps"])
    assert '--target "$GITHUB_SHA"' in publish and "--verify-tag" in publish
    assert "GITHUB_REF_NAME" not in publish  # the tag comes from verify, for both triggers


def test_a_branch_keeps_the_commit_until_its_tag_exists():
    """main can get other workflow files during a release, and GitHub then refuses the tag (it did for 1.16.0)."""
    jobs = yaml.safe_load((ROOT / ".github/workflows/release.yml").read_text())["jobs"]
    keep = jobs["keep"]
    assert keep["needs"] == "verify" and keep["permissions"] == {"contents": "write"} and len(keep["steps"]) == 1
    assert keep["env"]["BRANCH"] == "releasing/${{ needs.verify.outputs.tag }}"
    assert '-f sha="$GITHUB_SHA"' in keep["steps"][0]["run"]
    names = [s.get("name") for s in jobs["release"]["steps"]]
    assert names[-2:] == ["Create GitHub release", "Remove the branch that kept the commit"]  # only once the tag exists
    assert jobs["release"]["steps"][-1]["run"].endswith('/git/refs/heads/releasing/$TAG"')


def test_ci_builds_every_image_for_arm64():
    wf = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    job = wf["jobs"]["arm64-images"]
    run = " ".join(s.get("run", "") for s in job["steps"])
    assert "release_check.py --images" in run and "--platform linux/arm64" in run
    assert "platform.machine() == 'aarch64'" in run and "pytorch-mlp" in run


@pytest.mark.parametrize("name", ["ci.yml", "release.yml"])
def test_workflow_actions_are_pinned_to_commits_and_drop_the_token(name):
    """Public-repo hardening: a moved tag cannot change what runs, and checkout leaves no token on disk."""
    text = (ROOT / ".github/workflows" / name).read_text()
    wf = yaml.safe_load(text)
    steps = [s for job in wf["jobs"].values() for s in job["steps"] if "uses" in s]
    assert steps
    for step in steps:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
        if step["uses"].startswith("actions/checkout@"):
            assert step["with"]["persist-credentials"] is False
    # Each pin names the release it was taken from, for review and updates.
    assert all(re.search(r"@[0-9a-f]{40}  # v\d+\.\d+\.\d+$", line) for line in text.splitlines() if "uses:" in line)
    assert "pull_request_target" not in wf[True] and "workflow_run" not in wf[True]
    assert wf["permissions"] == {"contents": "read"}


def test_the_version_that_each_package_reports_is_checked():
    own = {k for k in rc.versions(ROOT) if k.endswith("__init__.py")}
    assert "packages/sdk-python/src/openlakehouse_sdk/__init__.py" in own  # it stayed behind from 1.1 to 1.7
