"""Projects in a folder (ADR-0087): what is read and written there, and the command line."""

import json

import httpx
import pytest
from openlakehouse_sdk.__main__ import main
from openlakehouse_sdk.client import read_project_folder
from test_client import _client

FILES = {
    "openlakehouse.json": '{"format": 1}\n',
    "models/a.sql": "SELECT 'é'\n",
    "models/a.json": "{}\n",
    "notebooks/n.py": "x = 1\n",
}


def _server(files=FILES, seen=None):
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path == "/api/projects/my lab/files"
        if req.method == "GET":
            return httpx.Response(200, json={"files": files, "state": "s1"})
        body = json.loads(req.content)
        if seen is not None:
            seen.append(body)
        dry = body.get("dry_run", True)
        changes = [
            {"kind": "model", "name": "a", "action": "update", "changes": ["sql"]},
            {"kind": "model", "name": "b", "action": "only_here", "changes": []},
            {"kind": "model", "name": "c", "action": "unchanged", "changes": []},
        ]
        return httpx.Response(200, json={"applied": not dry, "state": "s1", "changes": changes, "ignored": []})

    return _client(handler)


def test_export_writes_what_changed_and_deletes_only_when_asked(tmp_path, capsys):
    assert main(["export", "my lab", str(tmp_path)], _server()) == 0
    assert read_project_folder(tmp_path) == FILES
    (tmp_path / "models/old.sql").write_text("SELECT 1")
    (tmp_path / "models/NOTES.md").write_text("mine")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git/config").write_text("x")
    done = _server().export_project("my lab", tmp_path)
    assert done == {"written": [], "left_over": ["models/old.sql"]}
    assert (tmp_path / "models/old.sql").exists()
    assert main(["export", "my lab", str(tmp_path), "--prune"], _server()) == 0
    assert "deleted: models/old.sql" in capsys.readouterr().out
    assert not (tmp_path / "models/old.sql").exists()
    assert (tmp_path / "models/NOTES.md").exists() and (tmp_path / ".git/config").exists()


@pytest.mark.parametrize(
    "path",
    [
        "../x.sql",
        "/etc/x",
        "models/../../x",
        "C:/x",
        ".git/config",
        "models/C:/x.sql",
        "models/..sql",
        "notebooks/sub/x.py",
        "a\\..\\x",
    ],
)
def test_export_stays_inside_the_folder(tmp_path, path):
    with pytest.raises(ValueError, match="refusing"):
        _server({**FILES, path: "x"}).export_project("my lab", tmp_path / "in")
    assert not (tmp_path / "in").exists()


def test_import_shows_changes_and_applies_them_when_asked(tmp_path, capsys):
    assert main(["import", "my lab", str(tmp_path)], _server()) == 1
    assert "choose the folder that contains it" in capsys.readouterr().err
    _server().export_project("my lab", tmp_path)
    seen = []
    assert main(["import", "my lab", str(tmp_path)], _server(seen=seen)) == 0
    out = capsys.readouterr().out
    assert "~ model a (sql)" in out and "! model b (not in the folder, left alone)" in out
    assert "model c" not in out and "1 change to make (--apply makes them)" in out
    assert seen == [{"files": FILES}]
    assert main(["import", "my lab", str(tmp_path), "--apply"], _server(seen=seen)) == 0
    assert seen[-1] == {"files": FILES, "dry_run": False, "expected_state": "s1"}
    assert "1 change made" in capsys.readouterr().out
