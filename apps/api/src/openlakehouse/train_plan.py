"""What a model should learn from (ADR-0174): someone names a table and a column to predict, and this looks at the data
for the rest: the date to split by, the columns to use, and the ones to leave out because they tell the answer.

It reads the table through the read-only SQL tool as the caller, and only one line of figures a column comes back.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import sqlglot
from pyiceberg.expressions.parser import parse
from sqlglot import exp

from .security import Principal

# As in openlakehouse_ml.models, which this package does not import; a test compares them.
FAMILIES = ("sklearn-linear", "random-forest", "lightgbm", "xgboost", "catboost", "pytorch-mlp", "tabicl")
SAMPLE = 200_000
MOST_COLUMNS = 40
MOST_LABELS = 20  # as in openlakehouse_ml.tabular
TELLS_ANSWER = 0.3  # of a yes/no column. No column that is known in time explained that much in the data we looked at
TELLS_LABEL = 0.6  # of a text. Other known facts often go with a label, so more than for yes/no
TELLS_NUMBER = 0.95
NUMBERS = ("int", "long", "float", "double", "decimal", "bool")
LABELS = ("target_", "label_", "y_")  # never features (openlakehouse_ml.features)
KEY = re.compile(r"(^|_)(id|key|code|symbol|number|no)$", re.I)
YEAR = re.compile(r"(^|_)(year|month|period)$", re.I)


@dataclass(frozen=True)
class Column:
    name: str
    values: int
    empty: float  # share of rows
    tells: float  # share of the differences in the target that this column alone explains


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def row_filter(text: str) -> str:
    """A condition in the words of SQL, in the simpler form that the pipeline reads: ``is_paid`` becomes
    ``is_paid = TRUE``, and ``DATE '2020-01-01'`` the text alone. Raises ValueError."""
    if not text.strip():
        return ""
    try:
        tree = sqlglot.parse_one(f"SELECT 1 WHERE {text}", read="duckdb")
    except sqlglot.ParseError:
        raise ValueError(f"where is not a condition: {text[:200]}") from None
    found = tree.args.get("where") if isinstance(tree, exp.Select) else None
    if found is None or len([v for v in tree.args.values() if v]) > 2:
        raise ValueError("where must be one condition on the columns of the table")

    def simple(node: exp.Expression) -> exp.Expression:
        if isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal):
            return node.this
        yes_no = isinstance(node.parent, (exp.And, exp.Or, exp.Not, exp.Paren, exp.Where))
        if isinstance(node, exp.Column) and yes_no:
            return exp.EQ(this=node.copy(), expression=exp.true())
        return node

    out = str(found.transform(simple).this.sql(dialect="duckdb"))
    try:
        parse(out)
    except Exception:  # noqa: BLE001 — pyparsing raises its own family of errors
        raise ValueError(
            "where can only compare columns with values (=, <>, <, >, IN, BETWEEN, IS NULL) and join that with AND, OR "
            "and NOT. Write YEAR(day) >= 2020 as day >= '2020-01-01'"
        ) from None
    return out


def _group(c: str, kind: str) -> str:
    if not kind.startswith(NUMBERS) or kind == "boolean":
        return f"CAST({_q(c)} AS VARCHAR)"
    place = f"percent_rank() OVER (PARTITION BY {_q(c)} IS NULL ORDER BY {_q(c)})"
    step = f"floor({place} * (SELECT least(50, rows / 20) FROM a))"
    return f"CASE WHEN {_q(c)} IS NOT NULL THEN CAST({step} AS VARCHAR) END"


def look_sql(table: str, target: str, types: dict[str, str], where: str) -> str:
    """One row for each column: how many values, how often empty, and how much of the target it explains alone.

    Numbers are put into up to 50 groups of equal size, and an empty value is a group of its own: a column that is only
    filled in for the loans that failed gives itself away by that. Small groups are pulled towards the average."""
    cols = ", ".join(_q(c) for c in types)
    parts = []
    for c, kind in types.items():
        group = _group(c, kind)
        name = c.replace("'", "''")
        parts.append(
            f"SELECT '{name}' AS name, (SELECT count(DISTINCT {_q(c)}) FROM s) AS n_values, "
            f"(SELECT avg(CASE WHEN {_q(c)} IS NULL THEN 1 ELSE 0 END) FROM s) AS n_empty, "
            f"sum(n * power((r - m) * n / (n + least(20, rows / 100)), 2)) / nullif(max(total), 0) AS tells "
            f"FROM (SELECT g, count(*) AS n, avg(answer__) AS r FROM (SELECT {group} AS g, answer__ FROM s) GROUP BY g)"
            ", a"
        )
    kept = f"{_q(target)} IS NOT NULL" + (f" AND ({where})" if where else "")
    return (
        f"WITH s AS MATERIALIZED (SELECT * FROM (SELECT CAST({_q(target)} AS DOUBLE) AS answer__, {cols} "
        f"FROM lakehouse.{table} WHERE {kept}) USING SAMPLE reservoir({SAMPLE} ROWS) REPEATABLE (7)), "
        "a AS MATERIALIZED (SELECT avg(answer__) AS m, var_pop(answer__) * count(*) AS total, count(*) AS rows FROM s) "
        + " UNION ALL ".join(parts)
        + " UNION ALL SELECT '', rows, 0, m FROM a"
    )


def look_sql_labels(table: str, target: str, types: dict[str, str], where: str) -> str:
    """The same for a text target. What a column explains is how much better its groups tell the labels apart than all
    rows together do (the tau of Goodman and Kruskal), which for two labels is the figure of a yes/no column. The last
    row has the share of the rows that the twenty most common labels cover instead of an average."""
    parts = []
    for c, kind in types.items():
        group, name = _group(c, kind), c.replace("'", "''")
        parts.append(
            f"SELECT '{name}' AS name, (SELECT count(DISTINCT {_q(c)}) FROM s) AS n_values, "
            f"(SELECT avg(CASE WHEN {_q(c)} IS NULL THEN 1 ELSE 0 END) FROM s) AS n_empty, "
            "sum(n * (own - 2 * mixed + same) * power(n / (n + least(20, rows / 100)), 2)) "
            "/ nullif(max(rows * (1 - same)), 0) AS tells "
            "FROM (SELECT g, sum(c) AS n, sum(c * c) / power(sum(c), 2) AS own, sum(c * share) / sum(c) AS mixed "
            f"FROM (SELECT g, answer__, count(*) AS c FROM (SELECT {group} AS g, answer__ FROM s) GROUP BY ALL) "
            "JOIN p USING (answer__) GROUP BY g), a"
        )
    kept = f"{_q(target)} IS NOT NULL" + (f" AND ({where})" if where else "")
    cols = ", ".join(_q(c) for c in types)
    return (
        f"WITH s AS MATERIALIZED (SELECT * FROM (SELECT CAST({_q(target)} AS VARCHAR) AS answer__, {cols} "
        f"FROM lakehouse.{table} WHERE {kept}) USING SAMPLE reservoir({SAMPLE} ROWS) REPEATABLE (7)), "
        "p AS MATERIALIZED (SELECT answer__, count(*) / sum(count(*)) OVER () AS share FROM s GROUP BY 1), "
        "a AS MATERIALIZED (SELECT (SELECT sum(share * share) FROM p) AS same, count(*) AS rows, "
        f"(SELECT sum(share) FROM (SELECT share FROM p ORDER BY share DESC LIMIT {MOST_LABELS})) AS covered FROM s) "
        + " UNION ALL ".join(parts)
        + " UNION ALL SELECT '', rows, (SELECT count(*) FROM p), covered FROM a"
    )


def plan(p: Principal, args: dict[str, Any]) -> dict[str, Any]:
    """A run of ``train_tabular`` as a proposal, with what was left out and why. Raises ValueError with what to fix."""
    from . import actions
    from .drafts import _line, _tool

    table = str(args.get("table") or "").strip().removeprefix("lakehouse.").replace('"', "")
    if not re.fullmatch(r"[A-Za-z_]\w*\.[A-Za-z_]\w*", table):
        raise ValueError("table must be <namespace>.<table>")
    ns, name = table.split(".")
    schema = {f["name"]: str(f["type"]) for f in _tool(p, "describe_table", {"namespace": ns, "table": name})["schema"]}
    known = {c.lower(): c for c in schema}

    def column(what: str, value: Any) -> str:
        found = known.get(str(value or "").strip().strip('"').lower())
        if found is None:
            raise ValueError(f"{what}: {table} has no column {value!r}. Its columns are {', '.join(list(schema)[:60])}")
        return found

    target = column("target", args.get("target"))
    if not schema[target].startswith((*NUMBERS, "string")):
        raise ValueError(
            f"{target} is {schema[target]}: a model predicts a number, a yes/no column or a text with a few different "
            "values. If there is none, propose a SQL model first that adds one, such as status = 'late' AS is_late"
        )
    yes_no, label = schema[target] == "boolean", schema[target] == "string"
    where = row_filter(str(args.get("where") or ""))
    asked = args.get("leave_out") or []
    asked = asked if isinstance(asked, list) else [x for x in str(asked).split(",") if x.strip()]
    unwanted = {column("leave_out", c) for c in asked}

    times = [c for c, t in schema.items() if t.startswith(("date", "timestamp"))] or [
        c for c, t in schema.items() if YEAR.search(c) and t in ("int", "long")
    ]
    if args.get("time_column"):
        times = [column("time_column", args["time_column"])]
    if not times:
        raise ValueError(
            f"{table} has no date: a model is tested on the newest rows, so it needs to know when a row was"
        )
    usable = {
        c: t
        for c, t in schema.items()
        if c not in (target, times[0]) and t.startswith((*NUMBERS, "string")) and not c.startswith(LABELS)
    }
    if not usable:
        raise ValueError(f"{table} has no other column of numbers or text to learn from")
    look = (look_sql_labels if label else look_sql)(table, target, usable, where)
    rows = _tool(p, "run_sql", {"sql": look, "limit": len(usable) + 1})["rows"]
    found = {str(r[0]): r for r in rows}
    n, average = int(found[""][1]), float(found[""][3] or 0)
    if n < 100:
        raise ValueError(
            f"only {n} rows have a value for {target}{' with that filter' if where else ''}: too few to learn"
        )
    if yes_no and not 0 < average < 1:
        raise ValueError(f"{target} is always {'yes' if average else 'no'} in these rows, so there is nothing to learn")
    values = int(found[""][2]) if label else 0
    if label and (values < 2 or average < 0.5):
        raise ValueError(
            f"{target} has {values} different values"
            + (f", and the {MOST_LABELS} most common ones are only {average:.0%} of the rows" if values > 1 else "")
            + ". A model chooses one of up to 20 labels: propose a SQL model first that puts them into groups"
        )
    seen = [Column(c, int(found[c][1]), float(found[c][2] or 0), float(found[c][3] or 0)) for c in usable]

    text = [x for x in seen if usable[x.name] == "string"]
    single = {x.name for x in text if x.values > n / 2} | {
        x.name for x in seen if x.values >= 0.99 * n and KEY.search(x.name)
    }
    limit = TELLS_ANSWER if yes_no else TELLS_LABEL if label else TELLS_NUMBER
    after = [x for x in seen if x.tells >= limit and x.name not in unwanted]
    same = {x.name for x in seen if x.values < 2 and x not in after}
    # The newest rows are of years that the model has not seen.
    years = {x.name for x in seen if YEAR.search(x.name) and usable[x.name] in ("int", "long")}
    out = unwanted | single | same | years | {x.name for x in after}
    kept = sorted((x for x in seen if x.name not in out), key=lambda x: -x.tells)[:MOST_COLUMNS]
    # The pipeline wants a column that says what a row is about, and does not learn from it.
    told_by = {x.name for x in after}
    spare = [x.name for x in seen if x.name in single] or [x.name for x in seen if x.name in out - told_by]
    spare = spare or [x.name for x in after]
    who = next(iter(sorted(spare, key=lambda c: (not KEY.search(c), list(schema).index(c)))), None)
    if who is None:
        least = min(kept, key=lambda x: (not KEY.search(x.name), x.tells))
        who, kept = least.name, [x for x in kept if x is not least]
    features = [c for c in schema if c in {x.name for x in kept}]
    if not features:
        raise ValueError(
            f"nothing is left to learn from: {', '.join(x.name for x in after)} tell the answer, and the other columns "
            "are the same in every row or different in every row"
        )
    model = re.sub(r"[^a-z0-9]+", "_", str(args.get("model_name") or f"{name}_{target}").lower()).strip("_")[:48]
    params = {
        "feature_table": table,
        "target": target,
        "features": ",".join(features),
        "where": where,
        "time_column": times[0],
        "entity_column": who,
        "model_name": model if model[:1].isalpha() else f"m_{model}"[:48],
    }
    family = str(args.get("model_family") or "best").strip().lower()
    if family not in (*FAMILIES, "best"):
        raise ValueError(f"model_family must be one of {', '.join(FAMILIES)}, or best")
    params["model_family"] = family
    actions.check_params("train_tabular", params)
    told = [f"{x.name} (tells {min(x.tells, 1):.0%} of it)" for x in sorted(after, key=lambda x: -x.tells)]
    kind = f"whether {target} is yes ({average:.1%} of the rows)" if yes_no else target
    if label:
        kind = f"which {target} a row has, one of {min(values, MOST_LABELS)}"
    reason = f"Learns {kind} from {len(features)} columns of {table}, and is tested on the newest rows by {times[0]}."
    if family == "best":
        reason += " Tries every kind of model and keeps the one that does best on later rows."
    if family == "tabicl":
        reason += " Uses TabICL, an open foundation model for tables: it reads a sample of the rows and is not trained."
    if told:
        reason += f" Left out, because they nearly tell the answer and may be filled in afterwards: {', '.join(told)}."
    if asked := str(args.get("reason") or "").strip():
        reason = f"{_line(asked, 200)} {reason}"
    return {"pipeline": "train_tabular", "params": params, "reason": reason[:1000]}
