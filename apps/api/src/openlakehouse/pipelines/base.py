"""Pipeline plugin contract.

A pipeline is a named, ordered list of steps. Domain packages register pipelines through the
``openlakehouse.pipelines`` entry-point group, so new pipelines and connectors are added without
modifying the control plane::

    [project.entry-points."openlakehouse.pipelines"]
    markets_medallion = "openlakehouse_markets.pipeline:pipeline"

Steps receive a :class:`StepContext` giving them catalog/engine access plus hooks for logging,
data-quality results and lineage. The context is the only API a pipeline should depend on.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import pyarrow as pa
from pyiceberg.catalog import Catalog


@dataclass(frozen=True)
class Param:
    name: str
    type: str  # "string" | "integer" | "number" | "boolean" | "date"
    default: Any
    description: str = ""


@dataclass
class StepOutcome:
    rows_in: int | None = None
    rows_out: int | None = None
    snapshot_id: int | None = None
    message: str | None = None


class StepContext(Protocol):
    run_id: str
    pipeline: str
    params: dict[str, Any]
    catalog: Catalog

    def sql(self, query: str) -> pa.Table: ...
    def log(self, message: str, level: str = "INFO") -> None: ...
    def quality(
        self, table: str, check: str, passed: bool, observed: Any = None, expected: Any = None, warn_only: bool = False
    ) -> bool: ...
    def lineage(self, sources: list[str], targets: list[str]) -> None: ...


@dataclass(frozen=True)
class Step:
    name: str
    description: str
    fn: Callable[[StepContext], StepOutcome]
    inputs: list[str] = field(default_factory=list)
    outputs: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Refresh:
    """When new data comes, and what a run needs to get only that. ``None`` as a value takes the parameter's default."""

    cron: str
    timezone: str = "UTC"
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Join:
    """``table.column`` names a row of ``to``, where ``to_column`` is there once (ADR-0134). Without ``to_column``, it
    has the same name."""

    table: str
    to: str
    column: str
    to_column: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "to_column", self.to_column or self.column)


@dataclass(frozen=True)
class Headline:
    """A number of a Gold table that people follow over time (ADR-0160). The platform says what is new about it, such as
    "the highest since March 2008". ``value`` and ``period`` are columns, ``where`` picks one row for each period."""

    title: str
    table: str
    value: str
    period: str
    unit: str = "%"  # "%", "USD", or a word that follows the number
    where: str = "true"
    digits: int | None = None  # after the point, for numbers such as interest rates. None: as fits the size


@dataclass(frozen=True)
class Pipeline:
    name: str
    title: str
    description: str
    domain: str
    steps: list[Step]
    params: list[Param] = field(default_factory=list)
    # Optional check of the resolved parameters (raise ValueError); runs at submit time, so a schedule or
    # run with invalid values is refused before anything is queued.
    validate: Callable[[dict[str, Any]], None] | None = field(default=None, compare=False)
    # Parameters of earlier versions that no longer do anything. A stored schedule may still send them: ignored.
    retired_params: tuple[str, ...] = ()
    # What people call the data it brings, such as "interest rate". When somebody asks for it before the first run, the
    # assistant says that this pipeline can load it (ADR-0124). Leave out words that many questions have, as "price".
    topics: tuple[str, ...] = ()
    # Address of the terms that whoever loads the data agrees to. Such a source is never loaded along with others.
    terms: str | None = None
    # A question that its Gold tables answer. The page of the assistant offers it once the data is loaded (ADR-0128).
    example: str | None = None
    # The schedule that keeps loaded data up to date, offered with one click (ADR-0129).
    refresh: Refresh | None = None
    # How its tables fit together, and to the tables of other pipelines (ADR-0134).
    joins: tuple[Join, ...] = ()
    # The few numbers of its Gold tables that people look at first (ADR-0160).
    headlines: tuple[Headline, ...] = ()

    def refresh_params(self, last: dict[str, Any] | None) -> dict[str, Any]:
        """What a scheduled run gets: the choices of the last run, such as which stations, but not its dates."""
        given = self.refresh.params if self.refresh else {}
        kept = {
            p.name: (last or {})[p.name]
            for p in self.params
            if p.type != "date" and p.name in (last or {}) and (last or {})[p.name] != p.default
        }
        return {k: v for k, v in {**kept, **given}.items() if v is not None}

    def resolve_params(self, given: dict[str, Any] | None) -> dict[str, Any]:
        given = {k: v for k, v in (given or {}).items() if k not in self.retired_params}
        known = {p.name for p in self.params}
        unknown = set(given) - known
        if unknown:
            raise ValueError(f"Unknown parameters: {sorted(unknown)}")
        out: dict[str, Any] = {}
        for p in self.params:
            v = given.get(p.name, p.default)
            if v is not None:
                caster = {
                    "integer": int,
                    "number": float,
                    "string": str,
                    "date": str,
                    "boolean": lambda x: x if isinstance(x, bool) else str(x).lower() in ("1", "true"),
                }
                v = caster.get(p.type, lambda x: x)(v)
            out[p.name] = v
        if self.validate is not None:
            self.validate(out)
        return out


class DataQualityError(RuntimeError):
    """Raised by a step when a blocking data-quality check fails."""
