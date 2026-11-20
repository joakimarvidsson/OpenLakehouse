import os

import pytest
from openlakehouse_notebooks import store as st


@pytest.fixture
def s(tmp_path):
    return st.NotebookStore(tmp_path)


def test_crud_roundtrip(s, tmp_path):
    f = s.write("proj", "nb1", "x = 1\n", create=True)
    assert f.as_dict()["file"] == "proj/nb1.py" and f.size == 6
    with pytest.raises(st.Conflict):
        s.write("proj", "nb1", "x = 2\n", create=True)
    s.write("proj", "nb1", "x = 2\n", create=False)
    assert s.read("proj", "nb1") == "x = 2\n"
    assert [x.name for x in s.list("proj")] == ["nb1"]
    s.rename("proj", "nb1", "nb2")
    with pytest.raises(st.NotFound):
        s.read("proj", "nb1")
    s.write("proj", "nb3", "", create=True)
    with pytest.raises(st.Conflict):
        s.rename("proj", "nb2", "nb3")
    s.delete("proj", "nb2")
    assert [x.name for x in s.list("proj")] == ["nb3"]
    assert s.list("other") == []
    with pytest.raises(st.NotFound):
        s.write("proj", "missing", "", create=False)
    # no temp files left behind
    assert sorted(os.listdir(tmp_path / "proj")) == ["nb3.py"]


@pytest.mark.parametrize("bad", ["..", "nb\n", "../x", "a/b", ".x", "x.py", "", "a" * 65, "a\x00b", "é", " x"])
def test_names_validated(s, bad, tmp_path):
    with pytest.raises(st.Invalid):
        s.write("proj", bad, "", create=True)
    with pytest.raises(st.Invalid):
        s.write(bad, "nb", "", create=True)
    assert not any(p.name not in ("proj",) for p in tmp_path.iterdir())


def test_symlinks_refused(s, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    outside.mkdir()
    (outside / "victim.py").write_text("keep")
    os.symlink(outside, tmp_path / "linkdir")
    with pytest.raises(st.Invalid):
        s.list("linkdir")
    with pytest.raises(st.Invalid):
        s.write("linkdir", "victim", "pwned", create=False)
    os.mkdir(tmp_path / "proj")
    os.symlink(outside / "victim.py", tmp_path / "proj" / "evil.py")
    with pytest.raises(st.Invalid):
        s.read("proj", "evil")
    with pytest.raises(st.Invalid):
        s.write("proj", "evil", "pwned", create=False)
    with pytest.raises(st.Invalid):
        s.delete("proj", "evil")
    with pytest.raises(st.Invalid):
        s.rename("proj", "evil", "fine")
    assert s.list("proj") == []
    assert (outside / "victim.py").read_text() == "keep"


def test_size_limit(s):
    with pytest.raises(st.Invalid):
        s.write("proj", "big", "x" * (st.MAX_BYTES + 1), create=True)


def test_templates_are_valid_marimo_notebooks():
    import importlib.util

    for t in st.templates():
        src = st.template_source(t["name"])
        assert "openlakehouse_sdk.notebook import connect" in src
        path = st.TEMPLATE_DIR / st.TEMPLATES[t["name"]]["file"]
        spec = importlib.util.spec_from_file_location(f"tpl_{t['name'].replace('-', '_')}", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.app._maybe_initialize()  # parses cells and checks the dependency graph (cycles, redefinitions)
    with pytest.raises(st.Invalid):
        st.template_source("../store")


def test_archive_holds_only_regular_notebook_files(s, tmp_path):
    import io
    import tarfile

    s.write("research", "alpha", "import marimo\n", create=True)
    s.write("project-7", "beta", "x = 1\n", create=True)
    planted = s.root / "research" / "evil.py"
    os.symlink(tmp_path / "secret.txt", planted)  # a symlink planted by kernel code must not be archived
    (tmp_path / "secret.txt").write_text("host secret")
    data = s.archive()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        names = sorted(t.getnames())
        assert names == ["project-7/beta.py", "research/alpha.py"]
        assert b"host secret" not in data
