"""Entry point of the notebook container (ADR-0019).

Starts two things and exits (so the container restarts) if either stops:

* the marimo editor server: ``marimo edit <root>`` on :2718 under ``/notebooks``, token-protected. Users
  reach it only through the web container's nginx, which authenticates them against the API
  (``auth_request``) and injects the server token;
* the notebook agent on :2719 (internal network only): file operations for the API on the notebooks
  volume, and headless runs of a notebook as the calling user (a fresh process per run).

The container holds no platform credentials: no database, catalog, object-storage or JWT secrets.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from . import store as st

log = logging.getLogger("olh-notebooks")

ROOT = Path(os.environ.get("OLH_NOTEBOOKS_DIR", "/notebooks"))
BASE_URL = os.environ.get("OLH_NOTEBOOKS_BASE_URL", "/notebooks")
MARIMO_PORT = int(os.environ.get("OLH_MARIMO_PORT", "2718"))
AGENT_PORT = int(os.environ.get("OLH_AGENT_PORT", "2719"))
MAX_RUNS = int(os.environ.get("OLH_NOTEBOOK_MAX_RUNS", "2"))
MAX_TIMEOUT_S = int(os.environ.get("OLH_NOTEBOOK_RUN_TIMEOUT_S", "600"))
# Variables passed to marimo and its kernels; everything else (incl. the server token) is dropped.
KERNEL_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "OLH_URL", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "VIRTUAL_ENV")

_store = st.NotebookStore(ROOT)
_runs: asyncio.Semaphore | None = None


def _err(e: st.StoreError) -> JSONResponse:
    return JSONResponse({"detail": str(e)}, status_code=e.status)


async def _json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise st.Invalid("Request body must be a JSON object")
    return body


def _marimo_alive() -> bool:
    token = os.environ.get("OLH_NOTEBOOK_SERVER_TOKEN", "")
    try:
        r = httpx.get(
            f"http://127.0.0.1:{MARIMO_PORT}{BASE_URL}/health",
            headers={"Authorization": f"Bearer {token}"},
            timeout=3,
        )
        return r.status_code == 200
    except httpx.HTTPError:
        return False


async def health(request: Request) -> Response:
    alive = await asyncio.to_thread(_marimo_alive)
    return JSONResponse({"ok": alive, "marimo": alive}, status_code=200 if alive else 503)


async def archive(request: Request) -> Response:
    """Every notebook file as a tar.gz (platform backups, ADR-0024). Internal network only, like the other routes."""
    return Response(_store.archive(), media_type="application/gzip", headers={"Cache-Control": "no-store"})


async def templates(request: Request) -> Response:
    return JSONResponse(st.templates())


async def list_files(request: Request) -> Response:
    try:
        return JSONResponse([f.as_dict() for f in _store.list(request.path_params["project"])])
    except st.StoreError as e:
        return _err(e)


async def file_op(request: Request) -> Response:
    project, name = request.path_params["project"], request.path_params["name"]
    try:
        if request.method == "GET":
            info = _store.info(project, name).as_dict()
            info["source"] = _store.read(project, name)
            return JSONResponse(info)
        if request.method == "DELETE":
            _store.delete(project, name)
            return Response(status_code=204)
        body = await _json(request)
        if request.method == "POST":
            if body.get("source") is not None:
                source = str(body["source"])
            else:
                source = st.template_source(str(body.get("template") or "gold-features"))
            return JSONResponse(_store.write(project, name, source, create=True).as_dict(), status_code=201)
        if request.method == "PUT":
            if not isinstance(body.get("source"), str):
                raise st.Invalid("source (string) is required")
            return JSONResponse(_store.write(project, name, body["source"], create=False).as_dict())
    except st.StoreError as e:
        return _err(e)
    return Response(status_code=405)


async def rename(request: Request) -> Response:
    try:
        body = await _json(request)
        f = _store.rename(request.path_params["project"], request.path_params["name"], str(body.get("to", "")))
        return JSONResponse(f.as_dict())
    except st.StoreError as e:
        return _err(e)


def _run_env(home: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in KERNEL_ENV if k in os.environ}
    env.update({"HOME": home, "MPLCONFIGDIR": home, "TMPDIR": home})
    return env


async def run(request: Request) -> Response:
    """Execute a stored notebook as the caller: the API passes the caller's short-lived notebook token."""
    project, name = request.path_params["project"], request.path_params["name"]
    try:
        body = await _json(request)
        _store.info(project, name)
        path = _store._file(project, name)  # validated, plain file
    except st.StoreError as e:
        return _err(e)
    token = body.get("token")
    if not isinstance(token, str) or not token:
        return JSONResponse({"detail": "token is required"}, status_code=422)
    timeout = max(5, min(int(body.get("timeout_s") or 300), MAX_TIMEOUT_S))
    assert _runs is not None
    if _runs.locked():
        return JSONResponse({"detail": f"Too many concurrent notebook runs (max {MAX_RUNS})"}, status_code=429)
    async with _runs:
        work = tempfile.mkdtemp(prefix="olh-run-")
        try:
            # Run a private copy: the run never writes next to the stored notebook (no __marimo__/pycache).
            nb_copy = os.path.join(work, f"{name}.py")
            shutil.copyfile(path, nb_copy, follow_symlinks=False)
            result_path = os.path.join(work, "result.json")
            proc = await asyncio.create_subprocess_exec(
                sys.executable,
                "-I",
                "-B",
                "-m",
                "openlakehouse_notebooks.execute",
                nb_copy,
                result_path,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=work,
                env=_run_env(work),
                start_new_session=True,
            )
            started = time.monotonic()
            try:
                out, _ = await asyncio.wait_for(proc.communicate((token + "\n").encode()), timeout=timeout)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)
                await proc.wait()
                return JSONResponse(
                    {
                        "ok": False,
                        "error": f"Timeout: the notebook ran longer than {timeout}s and was stopped",
                        "outputs": [],
                        "values": {},
                        "elapsed_ms": int((time.monotonic() - started) * 1000),
                        "log": "",
                    }
                )
            log_text = out.decode("utf-8", errors="replace")[-20000:]
            try:
                import json

                with open(result_path, encoding="utf-8") as f:
                    result = json.load(f)
            except (OSError, ValueError):
                result = {
                    "ok": False,
                    "error": f"Notebook process exited with code {proc.returncode} without a result",
                    "outputs": [],
                    "values": {},
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                }
            result["log"] = log_text
            result["exit_code"] = proc.returncode
            return JSONResponse(result)
        finally:
            shutil.rmtree(work, ignore_errors=True)


def build_app() -> Starlette:
    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        global _runs
        _runs = asyncio.Semaphore(MAX_RUNS)
        yield

    return Starlette(
        routes=[
            Route("/health", health),
            Route("/templates", templates),
            Route("/files/{project}", list_files),
            Route("/files/{project}/{name}", file_op, methods=["GET", "POST", "PUT", "DELETE"]),
            Route("/files/{project}/{name}/rename", rename, methods=["POST"]),
            Route("/run/{project}/{name}", run, methods=["POST"]),
            Route("/archive", archive, methods=["GET"]),
        ],
        lifespan=lifespan,
    )


def marimo_command() -> list[str]:
    return [
        sys.executable,
        "-m",
        "marimo",
        "edit",
        str(ROOT),
        "--headless",
        "--host",
        "0.0.0.0",  # noqa: S104 — container-internal network only; no published port
        "--port",
        str(MARIMO_PORT),
        "--base-url",
        BASE_URL,
        "--token-password-file",
        "-",
        "--no-sandbox",
        "--skip-update-check",
        "--session-ttl",
        os.environ.get("OLH_NOTEBOOK_SESSION_TTL_S", "600"),
    ]


def start_marimo() -> subprocess.Popen[bytes]:
    token = os.environ.get("OLH_NOTEBOOK_SERVER_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("OLH_NOTEBOOK_SERVER_TOKEN must be set (>= 16 characters); run ./olh up to generate it")
    env = {k: os.environ[k] for k in KERNEL_ENV if k in os.environ}
    # stdout carries marimo's start banner, which prints the access token: discard it (logs go to stderr).
    proc = subprocess.Popen(  # noqa: S603 — fixed argv
        marimo_command(), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, env=env
    )
    assert proc.stdin is not None
    proc.stdin.write(token.encode() + b"\n")
    proc.stdin.close()
    return proc


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ROOT.mkdir(parents=True, exist_ok=True)
    config = uvicorn.Config(build_app(), host="0.0.0.0", port=AGENT_PORT, log_level="warning")  # noqa: S104
    server = uvicorn.Server(config)
    marimo = start_marimo()

    async def _watch() -> None:
        while marimo.poll() is None and not server.should_exit:
            await asyncio.sleep(1)
        if marimo.poll() is not None:
            log.error("marimo exited with code %s; stopping the container", marimo.returncode)
            server.should_exit = True

    async def _main() -> None:
        watcher = asyncio.create_task(_watch())
        await server.serve()
        watcher.cancel()

    try:
        asyncio.run(_main())
    finally:
        if marimo.poll() is None:
            marimo.terminate()
            try:
                marimo.wait(10)
            except subprocess.TimeoutExpired:
                marimo.kill()
    sys.exit(1 if marimo.returncode not in (0, None, -signal.SIGTERM) else 0)


if __name__ == "__main__":
    main()
