#!/usr/bin/env bash
# Platform backup (ADR-0024). Starts the built-in platform_backup pipeline on the running platform through the API
# (the same pipeline the scheduler runs, so the run is recorded with step logs), waits for it, and downloads the
# encrypted archive as the admin user. Nothing is written in plain form on the host or in the backup volume.
#
#   scripts/backup.sh                 # prints the path of backups/olh-<UTC timestamp>.tar.gz.enc (last line)
#
# Archives are encrypted with OLH_BACKUP_KEY (env file). Keep that key separate from the archives: without it the
# archive cannot be restored. Restore with scripts/restore.sh <archive>.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${OLH_ENV_FILE:-$ROOT/.env}"
set -a; source "$ENV_FILE"; set +a
OUT="$ROOT/backups"; mkdir -p "$OUT"; chmod 700 "$OUT"
export OLH_BACKUP_API="http://127.0.0.1:${OLH_API_PORT:-8000}/api" OLH_BACKUP_OUT="$OUT"

# Credentials are read from the environment inside Python, never passed on the command line.
python3 - <<'PY'
import json, os, sys, time, urllib.request

BASE = os.environ["OLH_BACKUP_API"]

def call(method, path, body=None, token=None, raw=False):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method)
    req.add_header("content-type", "application/json")
    if token:
        req.add_header("authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=1800) as r:
        payload = r.read()
    return payload if raw else (json.loads(payload) if payload else None)

token = call("POST", "/auth/login", {
    "username": os.environ.get("OLH_ADMIN_USER", "admin"),
    "password": os.environ["OLH_ADMIN_PASSWORD"],
})["access_token"]
run = call("POST", "/pipelines/platform_backup/runs", {"params": {}}, token)
while run["status"] not in ("succeeded", "failed"):
    time.sleep(3)
    run = call("GET", f"/pipelines/runs/{run['id']}", token=token)
logs = call("GET", f"/pipelines/runs/{run['id']}/logs", token=token) or []
for line in logs:
    print(f"[backup] {line.get('message', line)}" if isinstance(line, dict) else f"[backup] {line}", file=sys.stderr)
if run["status"] != "succeeded":
    sys.exit(f"[backup] run {run['id']} failed: {run.get('error')}")
name = next(b["name"] for b in call("GET", "/backups", token=token) if b["run_id"] == run["id"])
path = os.path.join(os.environ["OLH_BACKUP_OUT"], name)
fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "wb") as f:
    f.write(call("GET", f"/backups/{name}", token=token, raw=True))
print(path)
PY
