"""Numerai Classic domain plugin (ADR-0023): a medallion pipeline over the tournament data.

Each installation downloads its own copy from Numerai (ADR-0119). No Numerai data is in this repository, and no
submission path exists: ``numerai_submit`` is refused unless the operator enables a flag, and even then
this release contains no upload client.
"""

__version__ = "1.21.0"
