"""Headless execution of one marimo notebook in a fresh process (``POST /api/notebooks/.../run``).

Usage (by the runner only): ``python -I -B -m openlakehouse_notebooks.execute NOTEBOOK RESULT_JSON``
with the caller's platform token on stdin. The token is handed to the SDK in-process
(``openlakehouse_sdk.notebook.set_token``) and never placed in the environment or on the command line.
The result (outputs, scalar values, error) is written as JSON to RESULT_JSON.
"""

from __future__ import annotations

import importlib.util
import json
import math
import sys
import time
import traceback
from typing import Any

MAX_OUTPUT_CHARS = 64 * 1024
MAX_VALUES = 200


def _truncate(s: str, n: int = MAX_OUTPUT_CHARS) -> str:
    return s if len(s) <= n else s[:n] + f"... [{len(s) - n} more characters]"


def _frame_summary(value: Any) -> dict[str, Any] | None:
    shape = getattr(value, "shape", None)
    columns = getattr(value, "columns", None)
    if shape is None or columns is None or not isinstance(shape, tuple) or len(shape) != 2:
        return None
    return {"kind": "dataframe", "rows": int(shape[0]), "columns": [str(c) for c in list(columns)[:200]]}


def summarize_output(value: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"type": f"{type(value).__module__}.{type(value).__qualname__}"}
    frame = _frame_summary(value)
    if frame:
        out.update(frame)
    if hasattr(value, "to_dict") and type(value).__module__.startswith("altair"):
        try:
            spec = value.to_dict()
            out["kind"] = "chart"
            out["mark"] = (
                spec.get("mark") if isinstance(spec.get("mark"), str) else (spec.get("mark") or {}).get("type")
            )
        except Exception as e:  # noqa: BLE001 — summarising must never fail the run
            out["note"] = f"chart not serialisable: {e}"[:300]
    try:
        from marimo._output.formatting import try_format

        fmt = try_format(value)
        out["mimetype"] = fmt.mimetype
        out["data"] = _truncate(str(fmt.data))
    except Exception:  # noqa: BLE001
        out["mimetype"] = "text/plain"
        out["data"] = _truncate(repr(value))
    return out


def summarize_value(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | str):
        return value if not isinstance(value, str) else _truncate(value, 4096)
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    frame = _frame_summary(value)
    if frame:
        return frame
    return None


def run_notebook(path: str) -> dict[str, Any]:
    started = time.monotonic()
    result: dict[str, Any] = {"ok": False, "error": None, "traceback": None, "outputs": [], "values": {}}
    try:
        spec = importlib.util.spec_from_file_location("olh_notebook", path)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load {path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        app = getattr(module, "app", None)
        if app is None or not hasattr(app, "run"):
            raise RuntimeError("not a marimo notebook (no `app = marimo.App()`)")
        outputs, defs = app.run()
        result["outputs"] = [summarize_output(o) for o in outputs if o is not None]
        values: dict[str, Any] = {}
        for k, v in defs.items():
            if k.startswith("_") or len(values) >= MAX_VALUES:
                continue
            sv = summarize_value(v)
            if sv is not None or v is None:
                values[k] = sv
        result["values"] = values
        result["ok"] = True
    except BaseException as e:  # noqa: BLE001 — report every notebook failure, including SystemExit
        result["error"] = _truncate(f"{type(e).__name__}: {e}", 8192)
        result["traceback"] = _truncate("".join(traceback.format_exception(e)), 32768)
    result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
    return result


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m openlakehouse_notebooks.execute NOTEBOOK RESULT_JSON", file=sys.stderr)
        return 2
    notebook, result_path = args
    token = sys.stdin.readline().strip()
    from openlakehouse_sdk import notebook as nb

    nb.set_token(token or None)
    result = run_notebook(notebook)
    with open(result_path, "w", encoding="utf-8") as f:
        json.dump(result, f, default=str)
    return 0


if __name__ == "__main__":
    sys.exit(main())
