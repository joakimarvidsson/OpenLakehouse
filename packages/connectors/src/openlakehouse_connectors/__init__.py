"""OpenLakehouse ingestion connectors: ``ingest_sql``, ``ingest_rest`` and ``ingest_file`` (ADR-0016).

dlt is used only as the extraction layer. Its telemetry and file-based state are not used: resources
are iterated in-process and every write goes through the platform's PyIceberg catalog.
"""

from __future__ import annotations

import os

# Must be set before dlt is imported anywhere: no anonymous telemetry, quiet logs (dlt's request
# logging can include query strings).
os.environ.setdefault("RUNTIME__DLTHUB_TELEMETRY", "false")
os.environ.setdefault("RUNTIME__LOG_LEVEL", "WARNING")
