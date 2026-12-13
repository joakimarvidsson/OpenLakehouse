"""Spark Connect client used by table maintenance in the full profile (ADR-0018, ADR-0021).

Spark runs as a Connect server (``sc://spark:15002``) authenticated with a pre-shared bearer token. The stock
client only sends a token over TLS or to localhost, so the channel is built here: plaintext gRPC on the internal
platform network with the token added to every call (TLS termination is M6). Statements run through the
``lakehouse_rw`` catalog (writer principal), so only engineer-level operations (maintenance) use this module;
it is never reachable from user SQL.
"""

from __future__ import annotations

import re
import uuid
from collections import namedtuple
from typing import Any

from ..config import get_settings

CATALOG_RW = "lakehouse_rw"
_Details = namedtuple("_Details", ["method", "timeout", "metadata", "credentials", "wait_for_ready", "compression"])
_IDENT = re.compile(r"[a-z][a-z0-9_]{0,62}\.[a-z][a-z0-9_]{0,62}")


def _bearer_interceptor(token: str) -> Any:
    import grpc

    class _Bearer(
        grpc.UnaryUnaryClientInterceptor,
        grpc.UnaryStreamClientInterceptor,
        grpc.StreamUnaryClientInterceptor,
        grpc.StreamStreamClientInterceptor,
    ):
        md = ("authorization", f"Bearer {token}")

        def _d(self, d: Any) -> Any:
            return _Details(
                d.method, d.timeout, [*(d.metadata or []), self.md], d.credentials, d.wait_for_ready, d.compression
            )

        def intercept_unary_unary(self, cont, d, req):
            return cont(self._d(d), req)

        def intercept_unary_stream(self, cont, d, req):
            return cont(self._d(d), req)

        def intercept_stream_unary(self, cont, d, it):
            return cont(self._d(d), it)

        def intercept_stream_stream(self, cont, d, it):
            return cont(self._d(d), it)

    return _Bearer()


def spark_session(user: str = "openlakehouse-maintenance") -> Any:
    import grpc
    from pyspark.sql.connect.client import DefaultChannelBuilder
    from pyspark.sql.connect.session import SparkSession

    s = get_settings()
    if not (s.spark_connect_url and s.spark_connect_token):
        raise RuntimeError("Spark Connect is not configured (full profile only)")
    token = s.spark_connect_token.get_secret_value()

    class Builder(DefaultChannelBuilder):
        @property
        def secure(self) -> bool:
            return False

        @property
        def token(self) -> None:
            return None

        def toChannel(self) -> Any:  # noqa: N802 — pyspark API name
            ch = grpc.insecure_channel(self.endpoint, options=self._channel_options)
            return grpc.intercept_channel(ch, _bearer_interceptor(token), *self._interceptors)

    b = Builder(f"{s.spark_connect_url.rstrip('/')}/;user_id={user};session_id={uuid.uuid4()}")
    return SparkSession.builder.channelBuilder(b).create()


def rewrite_data_files(ident: str, target_bytes: int, min_input_files: int) -> dict[str, Any]:
    """``CALL lakehouse_rw.system.rewrite_data_files`` (bin-pack) for one table; returns Spark's counters."""
    if not _IDENT.fullmatch(ident):
        raise ValueError(f"invalid table identifier {ident!r}")
    spark = spark_session()
    try:
        rows = spark.sql(
            f"CALL {CATALOG_RW}.system.rewrite_data_files(table => '{ident}', strategy => 'binpack', "
            f"options => map('min-input-files', '{int(min_input_files)}', "
            f"'target-file-size-bytes', '{int(target_bytes)}'))"
        ).collect()
    finally:
        spark.stop()
    return {k: (int(v) if isinstance(v, int) else v) for k, v in rows[0].asDict().items()} if rows else {}
