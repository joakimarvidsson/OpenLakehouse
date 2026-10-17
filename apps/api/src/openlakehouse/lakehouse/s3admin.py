"""Least-privilege object-storage identities on RustFS (MinIO-compatible admin API, AWS SigV4).

Used for the MLflow server (ADR-0022): a user that may read/write/delete objects under
``s3://<bucket>/<prefix>/`` and list that prefix only, so the tracking server never holds the root keys and
cannot touch the Iceberg warehouse. Policies and users are created idempotently at API start-up (the root
credentials are already needed there for the warehouse bucket).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import json
import logging
from urllib.parse import quote, urlsplit

import httpx

from ..config import Settings, get_settings

log = logging.getLogger(__name__)

ADMIN_PREFIX = "/rustfs/admin/v3"


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sigv4_headers(
    method: str,
    url: str,
    body: bytes,
    access_key: str,
    secret_key: str,
    region: str,
    service: str = "s3",
    now: dt.datetime | None = None,
) -> dict[str, str]:
    """Headers (``Authorization``, ``x-amz-date``, ``x-amz-content-sha256``, ``host``) for an AWS SigV4 request."""
    u = urlsplit(url)
    now = now or dt.datetime.now(dt.UTC)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    host = u.netloc
    pairs = []
    for part in filter(None, u.query.split("&")):
        k, _, v = part.partition("=")
        pairs.append((quote(k, safe="-_.~"), quote(v, safe="-_.~")))
    canonical_query = "&".join(f"{k}={v}" for k, v in sorted(pairs))
    canonical_headers = f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n"
    signed_headers = "host;x-amz-content-sha256;x-amz-date"
    canonical_request = "\n".join(
        [method, quote(u.path or "/", safe="/-_.~"), canonical_query, canonical_headers, signed_headers, payload_hash]
    )
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical_request.encode()).hexdigest()])
    k = _sign(("AWS4" + secret_key).encode(), day)
    for part in (region, service, "aws4_request"):
        k = _sign(k, part)
    signature = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "host": host,
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "Authorization": f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed_headers}, "
        f"Signature={signature}",
    }


def prefix_policy(bucket: str, prefix: str) -> dict:
    """IAM policy: object read/write/delete under ``bucket/prefix/`` and listing of that prefix only."""
    prefix = prefix.strip("/")
    return {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:AbortMultipartUpload"],
                "Resource": [f"arn:aws:s3:::{bucket}/{prefix}/*"],
            },
            {
                "Effect": "Allow",
                "Action": ["s3:ListBucket"],
                "Resource": [f"arn:aws:s3:::{bucket}"],
                "Condition": {"StringLike": {"s3:prefix": [prefix, f"{prefix}/*"]}},
            },
        ],
    }


class RustFSAdmin:
    def __init__(self, s: Settings | None = None) -> None:
        self.s = s or get_settings()
        self.http = httpx.Client(timeout=15.0)

    def _call(self, method: str, op: str, query: str = "", body: bytes = b"") -> httpx.Response:
        url = f"{self.s.s3_endpoint.rstrip('/')}{ADMIN_PREFIX}/{op}" + (f"?{query}" if query else "")
        headers = sigv4_headers(
            method, url, body, self.s.s3_root_user, self.s.s3_root_password.get_secret_value(), self.s.s3_region
        )
        r = self.http.request(method, url, content=body, headers=headers)
        if r.status_code >= 300:
            raise RuntimeError(f"RustFS admin {op} -> {r.status_code}: {r.text[:300]}")
        return r

    def ensure_prefix_user(self, user: str, secret: str, bucket: str, prefix: str) -> None:
        """Create or update the policy ``user`` and the user (with ``secret``) and attach the policy."""
        policy = json.dumps(prefix_policy(bucket, prefix)).encode()
        self._call("PUT", "add-canned-policy", f"name={quote(user)}", policy)
        self._call(
            "PUT",
            "add-user",
            f"accessKey={quote(user)}",
            json.dumps({"secretKey": secret, "status": "enabled"}).encode(),
        )
        self._call(
            "PUT", "set-user-or-group-policy", f"policyName={quote(user)}&userOrGroup={quote(user)}&isGroup=false"
        )


def ensure_mlflow_storage(s: Settings | None = None) -> bool:
    """Create the MLflow server's prefix-scoped storage identity. Returns False when not configured."""
    s = s or get_settings()
    if s.mlflow_s3_secret is None:
        return False
    RustFSAdmin(s).ensure_prefix_user(
        s.mlflow_s3_user, s.mlflow_s3_secret.get_secret_value(), s.warehouse_bucket, s.mlflow_artifact_prefix
    )
    log.info(
        "MLflow storage identity %s ready (s3://%s/%s/)", s.mlflow_s3_user, s.warehouse_bucket, s.mlflow_artifact_prefix
    )
    return True
