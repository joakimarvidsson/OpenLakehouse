"""SQL models (ADR-0026): dbt-style SQL transformations materialized as Iceberg tables.

A *model* belongs to a workspace project and is one ``SELECT`` statement (DuckDB dialect) plus a target
namespace. Models reference each other with ``{{ ref('other_model') }}``, which compiles to the other model's
fully qualified table (``lakehouse.<namespace>.<name>``); any other lakehouse table is referenced directly.
The refs form a DAG; the ``sql_models`` pipeline builds the selected models in dependency order:

1. compile (resolve refs) and check that the result is exactly one ``SELECT``;
2. run it with the pipeline's write engine and collect the result as Arrow;
3. run the model's data tests on the result (``not_null``, ``unique``, ``accepted_values``, ``min_rows``,
   ``expression``); a failing blocking test stops the run *before* the table is written, so a model's table
   only ever holds data that passed its tests, and downstream models are not built from it;
4. create the Iceberg table (first run) or evolve its schema (``union_by_name``: new columns are added,
   dropped columns stay and become null) and atomically ``overwrite`` it; every run is a snapshot, so earlier
   builds remain available through time travel;
5. record lineage edges from the tables the SQL reads to the model's table.

Incremental models (``materialization="incremental"``) build in full the first time (or with ``full_refresh``);
afterwards the SQL is compiled with its ``{% if is_incremental() %} … {% endif %}`` block kept and ``{{ this }}``
pointing at the model's own table, so it selects only new rows, and the result is appended, or merged on the
model's ``unique_key`` (pyiceberg upsert: matching rows updated, others inserted). Data tests then check the new
batch, not the whole table.

Ownership: a model writes only to a table it created. The table carries the ``olh.model`` property
(``<project id>/<model name>``); an existing table without that exact property (a Bronze/Silver table of a
pipeline, another project's model) is never overwritten.

This module has no FastAPI dependency; the HTTP API is ``routers/models.py``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.compute as pc

from .pipelines.base import DataQualityError, Param, Pipeline, Step, StepContext, StepOutcome

NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
NAMESPACE_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")
COLUMN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
REF_RE = re.compile(r"\{\{\s*ref\(\s*(?:'([^']*)'|\"([^\"]*)\")\s*\)\s*\}\}")
THIS_RE = re.compile(r"\{\{\s*this\s*\}\}")
INCREMENTAL_BLOCK_RE = re.compile(r"\{%-?\s*if\s+is_incremental\(\)\s*-?%\}(.*?)\{%-?\s*endif\s*-?%\}", re.S)
TEMPLATE_RE = re.compile(r"\{\{|\{%")
MATERIALIZATIONS = ("table", "incremental")
MODEL_PROPERTY = "olh.model"
CATALOG = "lakehouse"
# Namespaces owned by platform pipelines or the platform itself; models cannot target them.
RESERVED_NAMESPACES = re.compile(r"(brz|slv|gld|sys|olh|information_schema)(_.*)?|pg_.*|main")
TEST_TYPES = ("not_null", "unique", "accepted_values", "min_rows", "expression")
MAX_MODELS = 200


class ModelError(ValueError):
    """An invalid model definition or project graph; nothing was built."""


@dataclass(frozen=True)
class DataTest:
    type: str
    column: str | None = None
    values: tuple[Any, ...] = ()
    min_rows: int | None = None
    expression: str | None = None
    warn_only: bool = False

    @classmethod
    def parse(cls, raw: dict[str, Any]) -> DataTest:
        if not isinstance(raw, dict):
            raise ModelError("a data test must be an object")
        t = raw.get("type")
        if t not in TEST_TYPES:
            raise ModelError(f"unknown data test type {t!r} (one of {', '.join(TEST_TYPES)})")
        unknown = set(raw) - {"type", "column", "values", "min_rows", "expression", "warn_only"}
        if unknown:
            raise ModelError(f"unknown data test fields: {sorted(unknown)}")
        col = raw.get("column")
        if t in ("not_null", "unique", "accepted_values"):
            if not isinstance(col, str) or not COLUMN_RE.fullmatch(col):
                raise ModelError(f"{t} test needs a column name")
        elif col is not None:
            raise ModelError(f"{t} test does not take a column")
        values: tuple[Any, ...] = ()
        if t == "accepted_values":
            vals = raw.get("values")
            if not isinstance(vals, list) or not vals or len(vals) > 1000:
                raise ModelError("accepted_values test needs 1 to 1000 values")
            if any(not isinstance(v, str | int | float | bool) for v in vals):
                raise ModelError("accepted_values must be strings, numbers or booleans")
            values = tuple(vals)
        min_rows = None
        if t == "min_rows":
            min_rows = raw.get("min_rows")
            if not isinstance(min_rows, int) or isinstance(min_rows, bool) or min_rows < 0:
                raise ModelError("min_rows test needs a non-negative integer min_rows")
        expression = None
        if t == "expression":
            expression = raw.get("expression")
            if not isinstance(expression, str) or not expression.strip() or len(expression) > 2000:
                raise ModelError("expression test needs a boolean SQL expression (at most 2000 characters)")
            _check_expression(expression)
        warn_only = raw.get("warn_only", False)
        if not isinstance(warn_only, bool):
            raise ModelError("warn_only must be a boolean")
        return cls(t, col, values, min_rows, expression, warn_only)

    def as_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"type": self.type}
        if self.column is not None:
            d["column"] = self.column
        if self.values:
            d["values"] = list(self.values)
        if self.min_rows is not None:
            d["min_rows"] = self.min_rows
        if self.expression is not None:
            d["expression"] = self.expression
        if self.warn_only:
            d["warn_only"] = True
        return d

    @property
    def label(self) -> str:
        if self.type == "min_rows":
            return f"min_rows >= {self.min_rows}"
        if self.type == "expression":
            return f"expression: {self.expression}"
        if self.type == "accepted_values":
            return f"accepted_values({self.column})"
        return f"{self.type}({self.column})"


def _check_expression(expr: str) -> None:
    """The expression must parse as a single scalar expression (no statements smuggled in)."""
    if ";" in expr or "--" in expr or "/*" in expr:
        raise ModelError("expression tests cannot contain ';' or comments")
    try:
        stmts = duckdb.extract_statements(f"SELECT ({expr}) FROM t")
    except duckdb.ParserException as e:
        raise ModelError(f"expression does not parse: {e}") from None
    if len(stmts) != 1 or stmts[0].type != duckdb.StatementType.SELECT:
        raise ModelError("expression must be a single boolean expression")


@dataclass(frozen=True)
class ModelDef:
    name: str
    namespace: str
    sql: str
    description: str = ""
    tests: tuple[DataTest, ...] = ()
    materialization: str = "table"
    unique_key: tuple[str, ...] = ()

    @property
    def incremental(self) -> bool:
        return self.materialization == "incremental"

    @property
    def table(self) -> str:
        """Catalog identifier ``<namespace>.<name>`` (what pyiceberg and lineage use)."""
        return f"{self.namespace}.{self.name}"

    @property
    def qualified(self) -> str:
        """The table as SQL sees it in the DuckDB/Trino ``lakehouse`` catalog."""
        return f"{CATALOG}.{self.namespace}.{self.name}"


def validate_name(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.fullmatch(name):
        raise ModelError("model names are 1-63 characters: lower-case letters, digits and '_', starting with a letter")
    return name


def validate_namespace(namespace: str) -> str:
    if not isinstance(namespace, str) or not NAMESPACE_RE.fullmatch(namespace):
        raise ModelError("namespaces are 1-63 characters: lower-case letters, digits and '_', starting with a letter")
    if RESERVED_NAMESPACES.fullmatch(namespace):
        raise ModelError(
            f"namespace {namespace!r} is reserved for platform pipelines (brz_/slv_/gld_/sys_/olh_); "
            "use a project namespace such as 'mdl_<project>'"
        )
    return namespace


def validate_materialization(materialization: str, unique_key: Iterable[str]) -> tuple[str, tuple[str, ...]]:
    if materialization not in MATERIALIZATIONS:
        raise ModelError(f"materialization must be one of {', '.join(MATERIALIZATIONS)}")
    keys = tuple(unique_key or ())
    if keys and materialization != "incremental":
        raise ModelError("unique_key only applies to incremental models")
    if len(keys) > 8 or len(set(keys)) != len(keys):
        raise ModelError("unique_key is at most 8 distinct columns")
    for k in keys:
        if not isinstance(k, str) or not COLUMN_RE.fullmatch(k):
            raise ModelError(f"invalid unique_key column {k!r}")
    return materialization, keys


def default_namespace(project_name: str) -> str:
    slug = re.sub(r"[^a-z0-9_]+", "_", project_name.lower()).strip("_") or "project"
    return f"mdl_{slug}"[:63].rstrip("_")


def refs(sql: str) -> list[str]:
    """Names referenced with ``{{ ref('…') }}``, in order of first use."""
    out: list[str] = []
    for m in REF_RE.finditer(sql):
        name = m.group(1) if m.group(1) is not None else m.group(2)
        validate_name(name)
        if name not in out:
            out.append(name)
    return out


def compile_sql(model: ModelDef, by_name: dict[str, ModelDef], incremental: bool = False) -> str:
    """Resolve refs (and, for incremental models, ``{{ this }}`` and the ``is_incremental()`` block) and check
    the result is exactly one SELECT. ``incremental`` keeps the block's contents (the table already exists);
    otherwise the block is removed (first build or full refresh)."""
    sql = model.sql
    if model.incremental:
        sql = INCREMENTAL_BLOCK_RE.sub(lambda m: m.group(1) if incremental else "", sql)
        sql = THIS_RE.sub(model.qualified, sql)

    def sub(m: re.Match[str]) -> str:
        name = m.group(1) if m.group(1) is not None else m.group(2)
        target = by_name.get(name)
        if target is None:
            raise ModelError(f"model {model.name!r} references unknown model {name!r}")
        return target.qualified

    compiled = REF_RE.sub(sub, sql).strip().rstrip(";").strip()
    if TEMPLATE_RE.search(compiled):
        extra = "" if model.incremental else " (incremental models also support {{ this }} and is_incremental())"
        raise ModelError(
            f"model {model.name!r}: only {{{{ ref('name') }}}}, {{{{ this }}}} and "
            f"{{% if is_incremental() %}}…{{% endif %}} templates are supported{extra}"
        )
    try:
        stmts = duckdb.extract_statements(compiled)
    except duckdb.ParserException as e:
        raise ModelError(f"model {model.name!r}: SQL parse error: {e}") from None
    if len(stmts) != 1:
        raise ModelError(f"model {model.name!r}: a model is exactly one SELECT statement")
    if stmts[0].type != duckdb.StatementType.SELECT:
        raise ModelError(f"model {model.name!r}: a model is a SELECT statement, not {stmts[0].type.name}")
    return compiled


def source_tables(compiled: str) -> list[str]:
    """``<namespace>.<table>`` identifiers in the lakehouse catalog that a compiled model reads (for lineage)."""
    import sqlglot
    from sqlglot import exp

    try:
        tree = sqlglot.parse_one(compiled, read="duckdb")
    except sqlglot.errors.ParseError:
        return []
    out: list[str] = []
    for t in tree.find_all(exp.Table):
        cat, db, name = t.catalog, t.db, t.name
        if not db or not name:
            continue
        if cat and cat != CATALOG:
            continue
        ident = f"{db}.{name}"
        if ident not in out:
            out.append(ident)
    return out


@dataclass
class PlannedModel:
    model: ModelDef
    compiled: str
    depends_on: list[str]
    sources: list[str] = field(default_factory=list)
    compiled_incremental: str | None = None


def selected(select: str) -> list[tuple[str, bool]]:
    """The names in a ``select``, and whether each one means the models downstream of it."""
    return [(validate_name(x.removeprefix("+")), x.startswith("+")) for x in select.split()]


def plan(models: Iterable[ModelDef], select: str | None = None) -> list[PlannedModel]:
    """Compile every model and order them topologically (ties broken by name, so the order is stable).

    ``select``: build only the named model and everything upstream of it (empty or None = all models).
    ``+name`` selects the model and everything *downstream* of it instead. Several are separated by spaces.
    """
    models = list(models)
    if len(models) > MAX_MODELS:
        raise ModelError(f"at most {MAX_MODELS} models per project")
    by_name: dict[str, ModelDef] = {}
    tables: dict[str, str] = {}
    for m in models:
        if m.name in by_name:
            raise ModelError(f"duplicate model name {m.name!r}")
        if m.table in tables:
            raise ModelError(f"models {tables[m.table]!r} and {m.name!r} both write {m.table}")
        by_name[m.name] = m
        tables[m.table] = m.name
    deps = {m.name: refs(m.sql) for m in models}
    for name, ds in deps.items():
        for d in ds:
            if d not in by_name:
                raise ModelError(f"model {name!r} references unknown model {d!r}")
            if d == name:
                raise ModelError(f"model {name!r} references itself")

    # Kahn's algorithm with a sorted ready set: deterministic order, and a cycle leaves nodes behind.
    indeg = {n: len(ds) for n, ds in deps.items()}
    children: dict[str, list[str]] = {n: [] for n in deps}
    for n, ds in deps.items():
        for d in ds:
            children[d].append(n)
    ready = sorted(n for n, k in indeg.items() if k == 0)
    order: list[str] = []
    while ready:
        n = ready.pop(0)
        order.append(n)
        for c in children[n]:
            indeg[c] -= 1
            if indeg[c] == 0:
                ready.append(c)
                ready.sort()
    if len(order) != len(deps):
        cyclic = sorted(n for n in deps if n not in order)
        raise ModelError(f"models form a cycle: {', '.join(cyclic)}")

    if chosen := selected(select or ""):
        keep: set[str] = set()
        for name, downstream in chosen:
            if name not in by_name:
                raise ModelError(f"no model named {name!r}")
            edges = children if downstream else deps
            found, stack = {name}, [name]
            while stack:
                for nxt in edges[stack.pop()]:
                    if nxt not in found:
                        found.add(nxt)
                        stack.append(nxt)
            keep |= found
        order = [n for n in order if n in keep]

    out: list[PlannedModel] = []
    for n in order:
        m = by_name[n]
        compiled = compile_sql(m, by_name)
        inc = compile_sql(m, by_name, incremental=True) if m.incremental else None
        sources = [t for t in source_tables(inc or compiled) if t != m.table]
        out.append(PlannedModel(m, compiled, deps[n], sources, inc))
    return out


# ------------------------------------------------------------------ data tests


def _quote(col: str) -> str:
    return '"' + col.replace('"', '""') + '"'


def run_test(test: DataTest, data: pa.Table) -> tuple[bool, Any, Any]:
    """Evaluate a test on the model's result. Returns (passed, observed, expected)."""
    if test.column is not None and test.column not in data.column_names:
        return False, "column missing", test.column
    if test.type == "min_rows":
        return data.num_rows >= (test.min_rows or 0), data.num_rows, f">= {test.min_rows}"
    if test.type == "not_null":
        nulls = data[test.column].null_count
        return nulls == 0, f"{nulls} null rows", "0 null rows"
    if test.type == "unique":
        col = data[test.column]
        distinct = len(pc.unique(col.drop_null())) if col.null_count < len(col) else 0
        dupes = (len(col) - col.null_count) - distinct
        return dupes == 0, f"{dupes} duplicate values", "0 duplicate values"
    from .lakehouse.query import connect

    con = connect()
    try:
        con.register("t", data)
        if test.type == "accepted_values":
            vals = pa.array(list(test.values))
            con.register("accepted", pa.table({"v": vals}))
            n = con.execute(
                f"SELECT count(*) FROM t WHERE {_quote(test.column)} IS NOT NULL AND "  # type: ignore[arg-type]
                f"{_quote(test.column)} NOT IN (SELECT v FROM accepted)"  # type: ignore[arg-type]
            ).fetchone()[0]
            return n == 0, f"{n} rows outside the accepted values", "0 rows"
        # expression: every row must satisfy it (NULL counts as a failure, like a CHECK that must hold).
        n = con.execute(f"SELECT count(*) FROM t WHERE NOT coalesce(({test.expression}), false)").fetchone()[0]
        return n == 0, f"{n} rows violate it", "0 rows"
    except duckdb.Error as e:
        return False, f"test error: {e}".splitlines()[0][:300], "a valid test"
    finally:
        con.close()


# ------------------------------------------------------------------ materialization


def normalize(data: pa.Table) -> pa.Table:
    """Cast Arrow types Iceberg cannot store to the nearest type it can (unsigned ints, large strings…)."""
    fields = []
    changed = False
    for f in data.schema:
        t = f.type
        nt = t
        if pa.types.is_unsigned_integer(t):
            nt = pa.int64() if t.bit_width >= 32 else pa.int32()
        elif pa.types.is_int8(t) or pa.types.is_int16(t):
            nt = pa.int32()
        elif pa.types.is_large_string(t) or pa.types.is_string_view(t):
            nt = pa.string()
        elif pa.types.is_large_binary(t):
            nt = pa.binary()
        elif pa.types.is_dictionary(t):
            nt = t.value_type
        elif pa.types.is_null(t):
            nt = pa.string()
        elif pa.types.is_timestamp(t) and t.unit in ("s", "ms", "ns"):
            nt = pa.timestamp("us", tz=t.tz)
        if nt != t:
            changed = True
        fields.append(pa.field(f.name, nt, nullable=True))
    if not changed and all(f.nullable for f in data.schema):
        return data
    schema = pa.schema(fields)
    return pa.Table.from_arrays([data[f.name].cast(f.type) for f in schema], schema=schema)


def owner_tag(project_id: str, model: str) -> str:
    return f"{project_id}/{model}"


def load_owned(catalog: Any, model: ModelDef, owner: str) -> Any | None:
    """The model's table if it exists (None if not). Raises if it exists but another owner created it."""
    from pyiceberg.exceptions import NoSuchTableError

    try:
        tbl = catalog.load_table(model.table)
    except NoSuchTableError:
        return None
    found = tbl.properties.get(MODEL_PROPERTY)
    if found != owner:
        raise ModelError(
            f"{model.table} exists and is not owned by this model ({MODEL_PROPERTY}={found!r}); refusing to write it"
        )
    return tbl


@dataclass
class WriteOutcome:
    mode: str  # created | replaced | appended | merged | unchanged
    rows: int
    snapshot_id: int | None
    inserted: int | None = None
    updated: int | None = None


def materialize(
    catalog: Any, model: ModelDef, data: pa.Table, owner: str, run_id: str, mode: str = "overwrite"
) -> WriteOutcome:
    """Write the model's result. ``mode``: ``overwrite`` (full refresh), ``append`` or ``merge`` (on the model's
    unique key). A missing table is always created and filled. The schema evolves additively first."""
    from .lakehouse.tables import DEFAULT_TABLE_PROPERTIES, conform, ensure_namespace

    data = normalize(data)
    ensure_namespace(catalog, model.namespace, {"comment": "SQL models (ADR-0026)"})
    tbl = load_owned(catalog, model, owner)
    created = tbl is None
    if created:
        props = {**DEFAULT_TABLE_PROPERTIES, MODEL_PROPERTY: owner}
        if model.description:
            props["comment"] = model.description[:1000]
        tbl = catalog.create_table(model.table, schema=data.schema, properties=props)
        mode = "overwrite"
    else:
        with tbl.update_schema() as upd:
            upd.union_by_name(data.schema)
        tbl = catalog.load_table(model.table)
    snap_props = {"olh.run_id": run_id, MODEL_PROPERTY: owner}
    batch = conform(data, tbl)
    out = WriteOutcome("created" if created else "replaced", batch.num_rows, None)
    if mode == "overwrite":
        tbl.overwrite(batch, snapshot_properties=snap_props)
    elif not batch.num_rows:
        out.mode = "unchanged"
    elif mode == "append":
        tbl.append(batch, snapshot_properties=snap_props)
        out.mode = "appended"
    elif mode == "merge":
        keys = list(model.unique_key)
        missing = [k for k in keys if k not in batch.column_names]
        if missing:
            raise ModelError(f"model {model.name}: unique_key columns {missing} are not in the result")
        dupes = batch.num_rows - batch.group_by(keys).aggregate([]).num_rows
        if dupes:
            raise ModelError(f"model {model.name}: {dupes} rows share a unique_key with another row in this batch")
        nulls = sum(batch[k].null_count for k in keys)
        if nulls:
            raise ModelError(f"model {model.name}: unique_key columns contain {nulls} null values")
        res = tbl.upsert(batch, join_cols=keys)
        out.mode, out.inserted, out.updated = "merged", res.rows_inserted, res.rows_updated
    else:  # pragma: no cover — internal callers only
        raise ValueError(mode)
    tbl = catalog.load_table(model.table)
    snap = tbl.current_snapshot()
    out.snapshot_id = snap.snapshot_id if snap else None
    return out


# ------------------------------------------------------------------ pipeline


Loader = Callable[[str], tuple[str, list[ModelDef]]]


def _load_from_db(project: str) -> tuple[str, list[ModelDef]]:
    """(project id, models) from the control-plane database."""
    from sqlalchemy import select

    from .db import Project, SqlModel, session_scope

    with session_scope() as db:
        proj = db.get(Project, project) or db.scalar(select(Project).where(Project.name == project))
        if proj is None:
            raise ModelError(f"project {project!r} not found")
        rows = db.scalars(select(SqlModel).where(SqlModel.project_id == proj.id).order_by(SqlModel.name)).all()
        return proj.id, [row_to_def(r) for r in rows]


def row_to_def(row: Any) -> ModelDef:
    return ModelDef(
        name=row.name,
        namespace=row.namespace,
        sql=row.sql,
        description=row.description or "",
        tests=tuple(DataTest.parse(t) for t in (row.tests or [])),
        materialization=getattr(row, "materialization", None) or "table",
        unique_key=tuple(getattr(row, "unique_key", None) or ()),
    )


_loader: Loader = _load_from_db


def build(ctx: StepContext, loader: Loader | None = None) -> StepOutcome:
    project = str(ctx.params.get("project") or "").strip()
    if not project:
        raise ModelError("parameter 'project' is required")
    project_id, models = (loader or _loader)(project)
    if not models:
        ctx.log(f"project {project!r} has no SQL models; nothing to build")
        return StepOutcome(rows_in=0, rows_out=0, message="no models")
    planned = plan(models, ctx.params.get("select") or None)
    ctx.log(f"building {len(planned)} model(s) in order: {', '.join(p.model.name for p in planned)}")
    total = 0
    snapshot = None
    failed_warn = 0
    full_refresh = bool(ctx.params.get("full_refresh"))
    for p in planned:
        m = p.model
        owner = owner_tag(project_id, m.name)
        sql, mode = p.compiled, "overwrite"
        if m.incremental and not full_refresh and load_owned(ctx.catalog, m, owner) is not None:
            sql, mode = p.compiled_incremental or p.compiled, "merge" if m.unique_key else "append"
        ctx.log(f"model {m.name} → {m.table} ({'full refresh' if mode == 'overwrite' else 'incremental ' + mode})")
        data = ctx.sql(sql)
        blocking = []
        for t in m.tests:
            ok, observed, expected = run_test(t, data)
            if not ctx.quality(m.table, t.label, ok, observed, expected, warn_only=t.warn_only):
                if t.warn_only:
                    failed_warn += 1
                else:
                    blocking.append(t.label)
        if blocking:
            raise DataQualityError(
                f"model {m.name}: data tests failed ({'; '.join(blocking)}); {m.table} was not written and "
                "downstream models were not built"
            )
        if ctx.params.get("dry_run"):
            ctx.log(f"dry run: {m.name} produced {data.num_rows} rows; table not written")
            total += data.num_rows
            continue
        res = materialize(ctx.catalog, m, data, owner, ctx.run_id, mode)
        snapshot = res.snapshot_id or snapshot
        total += data.num_rows
        ctx.lineage(p.sources or [f"model:{m.name}"], [m.table])
        detail = f", {res.inserted} inserted, {res.updated} updated" if res.mode == "merged" else ""
        ctx.log(f"model {m.name}: {res.mode} {data.num_rows} rows{detail} (snapshot {res.snapshot_id})")
    msg = f"{len(planned)} model(s), {total} rows"
    if failed_warn:
        msg += f", {failed_warn} warning test(s) failed"
    return StepOutcome(rows_in=None, rows_out=total, snapshot_id=snapshot, message=msg)


def _validate(params: dict[str, Any]) -> None:
    if not str(params.get("project") or "").strip():
        raise ValueError("parameter 'project' is required")
    selected(params.get("select") or "")


pipeline = Pipeline(
    name="sql_models",
    title="SQL models: build project transformations",
    description="Builds a project's SQL models (SELECT statements with {{ ref('model') }} dependencies) in "
    "dependency order into Iceberg tables, running each model's data tests before its table is written.",
    domain="platform",
    params=[
        Param("project", "string", "", "Workspace project whose models are built (name or id)"),
        Param(
            "select",
            "string",
            "",
            "Build one model and its upstream models ('+name': it and its "
            "downstream). Several: separate them with spaces",
        ),
        Param("dry_run", "boolean", False, "Run the SQL and the data tests without writing tables"),
        Param("full_refresh", "boolean", False, "Rebuild incremental models from scratch instead of adding to them"),
    ],
    steps=[Step("build_models", "Compile, test and materialize the project's SQL models", build)],
    validate=_validate,
)
