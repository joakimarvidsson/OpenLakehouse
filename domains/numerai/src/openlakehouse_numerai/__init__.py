"""Numerai Classic domain plugin (ADR-0023): a medallion pipeline over Numerai-shaped tournament data.

Only synthetic data is generated here. No Numerai data is bundled, downloaded or redistributed, and no
submission path exists: ``numerai_submit`` is refused unless the operator enables a flag, and even then
this release contains no upload client.
"""

__version__ = "1.16.0"
