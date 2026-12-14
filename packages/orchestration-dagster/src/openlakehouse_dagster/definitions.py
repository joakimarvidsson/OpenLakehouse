"""Dagster code location entry point (``dagster api grpc -m openlakehouse_dagster.definitions``).

Pipelines are discovered from the ``openlakehouse.pipelines`` entry points, exactly as the control
plane discovers them, so the API and the Dagster code server run identical plugins from one image.
"""

from __future__ import annotations

from openlakehouse import tracing
from openlakehouse.pipelines.execution import discover_pipelines

from .jobs import build_definitions

# Run workers load this module too, so pipeline spans are exported from Dagster runs as well (ADR-0038).
tracing.configure()
defs = build_definitions(discover_pipelines())
