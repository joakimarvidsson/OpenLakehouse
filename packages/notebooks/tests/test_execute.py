import json
import subprocess
import sys

from openlakehouse_notebooks import execute

NB = """import marimo

app = marimo.App()


@app.cell
def _():
    import pandas as pd
    from openlakehouse_sdk.notebook import current_token

    tok = current_token()
    df = pd.DataFrame({"a": [1, 2, 3]})
    ratio = float("nan")
    return df, ratio, tok


@app.cell
def _(df):
    df
    return
"""


def test_summaries():
    import pandas as pd

    assert execute.summarize_value(3) == 3
    assert execute.summarize_value(float("inf")) == "inf"
    assert execute.summarize_value(object()) is None
    assert execute.summarize_value(pd.DataFrame({"x": [1]})) == {"kind": "dataframe", "rows": 1, "columns": ["x"]}
    out = execute.summarize_output(pd.DataFrame({"x": [1, 2]}))
    assert out["kind"] == "dataframe" and out["rows"] == 2 and out["mimetype"]


def test_subprocess_run_reads_token_from_stdin_only(tmp_path):
    nb = tmp_path / "nb.py"
    nb.write_text(NB)
    res = tmp_path / "r.json"
    p = subprocess.run(  # noqa: S603
        [sys.executable, "-I", "-B", "-m", "openlakehouse_notebooks.execute", str(nb), str(res)],
        input="secret-token\n",
        capture_output=True,
        text=True,
        timeout=120,
        env={"PATH": "/usr/bin:/bin"},
        check=True,
    )
    assert p.returncode == 0
    r = json.loads(res.read_text())
    assert r["ok"] is True, r
    assert r["values"]["tok"] == "secret-token"
    assert r["values"]["df"] == {"kind": "dataframe", "rows": 3, "columns": ["a"]}
    assert r["values"]["ratio"] == "nan"
    assert r["outputs"][0]["kind"] == "dataframe"
    assert not (tmp_path / "__pycache__").exists()


def test_errors_reported(tmp_path):
    nb = tmp_path / "nb.py"
    nb.write_text("x = (\n")
    r = execute.run_notebook(str(nb))
    assert r["ok"] is False and r["error"].startswith("SyntaxError")
    nb.write_text("print('no app here')\n")
    assert "not a marimo notebook" in execute.run_notebook(str(nb))["error"]
