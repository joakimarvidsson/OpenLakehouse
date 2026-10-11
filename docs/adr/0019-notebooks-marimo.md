# 0019. Notebooks: marimo behind the platform, data access as the user

- Status: Accepted
- Date: 2026-10-11
- Refines: ADR-0006 (upstream UIs behind platform auth), ADR-0013 (modular control plane), ADR-0014 (catalog-enforced
  access)

## Context
Acceptance step 10 asks to "open the dataset in a Python notebook". Notebooks execute arbitrary code, so they are
the largest attack surface we add so far: the code can read files, open sockets, spawn processes and render
HTML/JS in the browser of whoever views the output. The platform's security model (ADR-0014) must still hold:
roles are enforced by the API and the catalog, not by the UI, and nothing a viewer runs may write data.

Options considered for the notebook itself (docs/research/component-matrix.md): marimo 0.25.1 (Apache-2.0,
reactive, notebooks are plain `.py` files that diff and review well, built-in SQL/table/chart widgets) and
JupyterLab 4.6 (BSD-3, `.ipynb` JSON, per-user servers via JupyterHub). marimo needs a single small server and
fits the lite profile; JupyterHub needs a hub, a spawner and per-user containers (full profile, M6 with OIDC).

Facts about marimo 0.25.1 that shaped the design (verified in its source and in the stack):
- `marimo edit <dir>` serves every notebook below a directory; `--base-url` works behind a reverse-proxy subpath,
  including the websocket; `--token-password-file` protects it, and it accepts the token as
  `Authorization: Bearer` on every request (so a proxy can inject it).
- Each editor session runs its kernel in a separate process; every execution request carries the HTTP request
  that triggered it (`mo.app_meta().request`: headers and cookies). So a kernel can learn who asked it to run a
  cell without the server holding any credential.
- marimo prints the access token in its start banner on stdout.
- `app.run()` executes a notebook as a script and returns outputs and definitions (it raises on the first
  failing cell).

## Decision
1. **marimo is the default notebook** (pinned `marimo==0.25.1`, `altair==6.3.0`; pandas, pyarrow, duckdb, numpy as
   in the API lock). JupyterLab/JupyterHub stay planned for the full profile (needs OIDC and per-user
   containers, M6); not built now.
2. **Notebooks belong to projects** and are files on a dedicated volume: `/notebooks/<project dir>/<name>.py`
   (project dir = the project name when it is a safe path segment, else `project-<id>`; names
   `[A-Za-z0-9][A-Za-z0-9_-]{0,63}`). The API (`/api/notebooks/...`) lists/reads (viewer+), creates from a template,
   saves, renames and deletes (engineer+). Templates: `gold-features` (connects with the SDK, runs SQL against
   `gld_markets.fct_daily_features`, shows a table and an Altair chart) and `blank`.
3. **The control plane never mounts the notebooks volume.** Kernel code can write that volume, so a planted
   symlink could otherwise make the API read or overwrite its own files. File operations happen in the notebook
   container's *agent* (`openlakehouse_notebooks.store`): no symlinks, plain files in plain directories one
   level below the root, atomic writes, 1 MiB limit. The API enforces roles and validates names, then forwards.
4. **One notebook container** (`openlakehouse/notebooks`, lite profile): a slim Python image with marimo, the SDK
   and the data libraries; no `openlakehouse-api` package, no catalog/storage clients configured. It runs the
   marimo editor (:2718) and the agent (:2719). Hardening: non-root (uid 10002), read-only root filesystem
   (tmpfs `/tmp` and home), `cap_drop: ALL`, `no-new-privileges`, `mem_limit` 2 GiB / 2 CPUs / 512 pids
   (`OLH_NOTEBOOKS_MEMORY`, `OLH_NOTEBOOKS_CPUS`), no published ports, no docker socket, and it is attached only to
   an **internal** network (`<network>-notebooks`, `internal: true`) shared with `api` and `web`: no route to the
   internet, Postgres, Polaris or RustFS. The only platform secret it holds is the marimo server token.
5. **Editor access goes through a separate notebook origin.** The web container's nginx serves `/notebooks/` on
   its own port (`OLH_NOTEBOOK_PORT`, default 8082; container port 8081). Notebook output is arbitrary HTML/JS; on the workspace origin
   it could read the session token from `sessionStorage`. A different port is a different origin.
   - `POST /api/notebooks/{project}/{name}/session` (engineer+, interactive session token only) sets the
     `olh_nb` cookie: HttpOnly, `SameSite=Strict`, `Path=/notebooks`, holding a **notebook token** (JWT,
     `typ=nb`, default 4 h, `OLH_NOTEBOOK_TOKEN_TTL_S`) and returns `/notebooks/?file=<dir>/<name>.py`. The UI
     opens it in a new tab; cookies are host-scoped, so the notebook origin receives it.
   - nginx `auth_request` sends every request on that origin (assets, API calls, the websocket upgrade) to
     `GET /api/notebook-server/auth`, which accepts only a valid notebook token of an active engineer+ user;
     then nginx replaces any `Authorization` header with the marimo server token. Unauthenticated requests get
     401, viewers/analysts 403. Sign-out clears the cookie (`DELETE /api/notebook-server/session`).
   - The editor is engineer+ because interactive code runs in the shared notebook container, which can write
     every notebook file (it is the same privilege as editing notebooks).
6. **Data access is the user's.** The SDK's `openlakehouse_sdk.notebook.connect()` builds a client from (a) the
   token the headless runner hands over in-process, (b) the `olh_nb` cookie of the request that triggered the
   cell (interactive), or (c) `OLH_TOKEN`/`OLH_TOKEN_FILE`. SQL then runs through `POST /api/sql/execute`
   (DuckDB or Trino, existing guard rules) and table reads through `POST /api/sql/export`
   (`Client.read_table()` → Arrow), i.e. with the reader catalog principal and vended read-only credentials for
   non-engineers. There is no service identity to fall back to.
7. **Notebook tokens are capped.** The API treats `typ=nb` tokens as at most `engineer` (admin routes return
   403 even when an admin opened or ran the notebook), and refuses them for `.../session` and `.../run`, so
   notebook code can neither mint nor extend tokens, nor start further runs. Disabled users lose access
   immediately (the user is re-read on every request).
8. **Headless runs**: `POST /api/notebooks/{project}/{name}/run` (viewer+, interactive session token only)
   mints a notebook token for the caller (lifetime = timeout + 60 s) and asks the agent to run a private copy of
   the stored file in a fresh process (`python -I -B -m openlakehouse_notebooks.execute`), passing the token on
   stdin (not in the environment or argv), with a minimal environment, a timeout (default 300 s, max
   `OLH_NOTEBOOK_RUN_TIMEOUT_S`) and at most `OLH_NOTEBOOK_MAX_RUNS` concurrent runs. The result is JSON: `ok`,
   `error`/`traceback`, summarised outputs and scalar/DataFrame values. Running is open to viewers because it
   executes engineer-authored code with the viewer's own identity: a viewer cannot change the code, and the API
   applies the viewer's role to everything the code does (viewers get 403 on SQL, analysts on writes).
   This deviates from the initial plan (engineer+): the deviation is what lets a viewer "open the dataset in a
   notebook" without the editor.

## Threat model
| Threat | Mitigation | Residual risk |
|---|---|---|
| Notebook code reads platform secrets | Container has no DB/catalog/S3/JWT secrets; internal network blocks Postgres/Polaris/RustFS; SDK talks only to the API | The marimo server token is readable by kernels (`/proc/1/environ`); it only grants what kernels already have (marimo access), nginx still demands a notebook session |
| Viewer/analyst writes data via a notebook | All data access through the API with the caller's token; SQL guard + reader principal + vended read-only credentials (ADR-0014); e2e: CTAS from a viewer- and an analyst-run notebook → 403 | none known |
| Kernel code escalates to admin | Notebook tokens capped at engineer; admin routes 403; no session/run minting with notebook tokens | An engineer can use an admin's capped token (= engineer rights) if the admin runs/opens the engineer's notebook |
| Session takeover between editor users | Editor is engineer+ and tokens are capped at engineer, so taking over a session (marimo allows it) never gains privileges; identity is re-read from the triggering request on each run | Python objects created by user A (e.g. an `olh` client) stay usable in A's kernel by another engineer who takes it over |
| Kernel plants symlinks to reach control-plane files | API has no notebooks volume; agent refuses symlinks/non-regular files, writes atomically with O_EXCL/link | none known |
| Malicious notebook output (XSS) against other users | Separate notebook origin (port); `olh_nb` HttpOnly + path-scoped; workspace token not reachable; notebook pages not framable | Same-host cookie scope: output on the notebook origin can act as the viewing engineer inside the editor |
| Data exfiltration to the internet | Internal-only network: no egress from the notebook container (also: no `pip install`) | Data the user may read can still be shown/downloaded in the browser (by design) |
| marimo editor features (file explorer over all project directories, built-in terminal, package panel) | Editor is engineer+; terminal/file explorer give the same access as running code in a cell (same container, same uid); package installs fail (no egress) | Project directories are not an access boundary (roles are global, as for projects today) |
| Resource exhaustion | mem/cpu/pids limits on the container, run timeout + concurrency limit, idle sessions closed after `OLH_NOTEBOOK_SESSION_TTL_S` (600 s) | One heavy kernel can slow other sessions in the same container |
| Token leakage | Tokens never in URLs, argv, env or logs; marimo's banner (prints its token) is discarded | — |

## Consequences
- Lite profile grows by one container (~250–350 MiB idle; each editor session adds a kernel process).
- Notebook files are backed up and restored with the platform (`notebooks.tar` in the backup archive) and are part
  of the persistence fingerprint in `scripts/acceptance.sh`.
- Remote access needs both origins behind TLS (M6): set `OLH_NOTEBOOKS_PUBLIC_URL` and
  `OLH_NOTEBOOK_COOKIE_SECURE=true` there.
- Per-user kernel isolation (separate containers per user) and JupyterLab come with JupyterHub (M6).
- Spark Connect is not exposed to notebooks: its token is engineer-level and has no per-user identity (ADR-0018).

## Alternatives
- **JupyterHub + per-user servers now**: strongest isolation, but needs OIDC, a spawner with the docker socket (or
  Kubernetes) and much more memory; planned for the full profile.
- **marimo with `--no-token` behind nginx only**: any container on the network could bypass auth; rejected.
- **Same-origin iframe embedding**: notebook output could read the workspace session token; rejected for a
  separate origin opened in a new tab.
- **Notebook writer/reader service credentials in the container** (direct PyIceberg/DuckDB): would make every
  notebook user act as the service principal; rejected.
