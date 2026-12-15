"""OpenTelemetry tracing (ADR-0038).

Off unless ``OLH_OTEL_ENDPOINT`` is set. Then every API request (except health and metrics), outgoing HTTP call
(Polaris, MLflow, the assistant model; W3C trace context is propagated, so Polaris spans join the same trace),
pipeline run and step, and DuckDB statement becomes a span exported over OTLP/HTTP.

What a span may carry: route templates, ids (user, run, query), pipeline and step names, environment, statement
type, row counts and outcomes. Never SQL text, parameters, rows, secrets or e-mail addresses.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Span, Status, StatusCode

from . import __version__
from .config import get_settings

log = logging.getLogger(__name__)

TRACER_NAME = "openlakehouse"
# Probes and scrapes are high-volume and uninteresting.
EXCLUDED_URLS = "api/health,api/metrics"

_configured = False


def configure(app: Any = None, *, exporter: Any = None) -> bool:
    """Install the tracer provider once and instrument ``app``. ``exporter`` replaces OTLP in tests (a later call
    adds its exporter). Returns True when tracing is on."""
    global _configured
    s = get_settings()
    if exporter is None and not s.otel_endpoint:
        return False
    if not _configured:
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
        from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

        resource = Resource.create(
            {
                "service.name": s.otel_service_name,
                "service.version": __version__,
                "deployment.environment.name": s.environment,
            }
        )
        provider = TracerProvider(resource=resource, sampler=ParentBased(TraceIdRatioBased(s.otel_sample_ratio)))
        if exporter is not None:
            provider.add_span_processor(SimpleSpanProcessor(exporter))
        else:
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            endpoint = s.otel_endpoint.rstrip("/") + "/v1/traces"
            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint, timeout=5)))
        trace.set_tracer_provider(provider)
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
        from opentelemetry.instrumentation.requests import RequestsInstrumentor

        HTTPXClientInstrumentor().instrument()
        RequestsInstrumentor().instrument()
        _configured = True
        log.info("tracing: exporting spans as %s", s.otel_service_name)
    elif exporter is not None:
        # Another test module installed the provider first: capture into this exporter as well.
        from opentelemetry.sdk.trace.export import SimpleSpanProcessor

        trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    if app is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        # Query strings are not recorded (they can carry search terms); the route template names the span.
        FastAPIInstrumentor.instrument_app(app, excluded_urls=EXCLUDED_URLS, exclude_spans=["receive", "send"])
    return True


def tracer() -> trace.Tracer:
    return trace.get_tracer(TRACER_NAME, __version__)


@contextmanager
def span(name: str, **attributes: Any) -> Iterator[Span]:
    """A span with ``olh.*`` attributes (None values dropped); records an exception and marks the span failed."""
    attrs = {f"olh.{k}": v for k, v in attributes.items() if v is not None}
    with tracer().start_as_current_span(name, attributes=attrs, record_exception=True) as sp:
        yield sp


def flush(timeout_ms: int = 5000) -> None:
    """Export buffered spans now (short-lived processes such as Dagster run workers); a no-op without tracing."""
    provider = trace.get_tracer_provider()
    if hasattr(provider, "force_flush"):
        provider.force_flush(timeout_ms)


def set_attrs(sp: Span, **attributes: Any) -> None:
    for k, v in attributes.items():
        if v is not None:
            sp.set_attribute(f"olh.{k}", v)


def fail(sp: Span, message: str) -> None:
    sp.set_status(Status(StatusCode.ERROR, message[:200]))
