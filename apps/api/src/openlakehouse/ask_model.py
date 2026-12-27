"""Asks a trained model about one case (ADR-0180): how likely is a loan of 50,000 dollars to a bar in Texas to fail?

People seldom know every column that a model reads. So the model answers the case many times, each time with the columns
that nobody gave taken from another real row of the table that it learned from, and the answer is the average, with the
range that the unknown columns leave open. The same is done without each thing that was given, which tells how much it
moved the answer.

The rows are read as the caller. There is no language model in this, so the small ones get it right as well: they fill
in what the user said, and pass the answer on.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import duckdb
from fastapi import HTTPException

from . import ml
from .config import get_settings
from .lakehouse.query import SqlRejected, query_service
from .security import Principal

log = logging.getLogger(__name__)

Read = Callable[[str], tuple[list[dict[str, str]], list[list[Any]]]]  # runs a query: columns with their type, and rows
# The answer for each row: a number or a chance, or the chance of each label (ADR-0183).
Predict = Callable[[list[dict[str, Any]]], Sequence[float] | Sequence[dict[str, float]]]

ROWS = 200  # real rows that stand in for what is not known
MOST_AT_ONCE = 1000  # rows a model answers in one call (openlakehouse_ml.serving)
MOST_EFFECTS = 12
SHOWN_VALUES = 20
KNOWN_FOR = 60.0  # seconds
YES, NO = ("yes", "true", "1", "y"), ("no", "false", "0", "n")


@dataclass(frozen=True)
class Trained:
    """The version of a registered model that answers: the promoted one, else the newest."""

    name: str
    version: int
    promoted: bool
    table: str
    target: str
    yes_no: bool
    where: str
    inputs: tuple[str, ...]
    metrics: dict[str, float] = field(default_factory=dict)
    check: dict[str, Any] = field(default_factory=dict)  # what check_model found last (ADR-0179)
    labels: tuple[str, ...] = ()  # those that it chooses from, most common first (ADR-0183)

    @property
    def predicts(self) -> str:
        if self.labels:
            return f"{self.target}, one of {'; '.join(self.labels)}"
        return f"the chance that {self.target} is true" if self.yes_no else self.target


def _json(text: str | None) -> dict[str, Any]:
    try:
        got = json.loads(text or "{}")
    except ValueError:
        return {}
    return got if isinstance(got, dict) else {}


def _labels(text: str | None) -> tuple[str, ...]:
    try:
        got = json.loads(text or "[]")
    except ValueError:
        return ()
    return tuple(str(x) for x in got) if isinstance(got, list) else ()


def pick(model: dict[str, Any], version: int | None = None) -> Trained | None:
    """From ``ml.model_summary``. None when no version is ready, or when it was not trained on a table here."""
    ready = [v for v in model["versions"] if v["status"] in (None, "READY")]
    champion = str(model["aliases"].get("champion", ""))
    if version is not None:
        ready = [v for v in ready if v["version"] == version]
    found = next((v for v in ready if str(v["version"]) == champion), ready[0] if ready else None)
    if found is None:
        return None
    tags, params = found["tags"], found["params"]
    table, target = tags.get("olh.feature_table"), tags.get("olh.target")
    inputs = tuple(x for x in (params.get("features") or "").split(",") if x)
    if not table or not target or not inputs:
        return None
    return Trained(
        name=model["name"],
        version=found["version"],
        promoted=str(found["version"]) == champion,
        table=table,
        target=target,
        yes_no=tags.get("olh.task") == "classification",
        where=tags.get("olh.where") or "",
        inputs=inputs,
        metrics={k: v for k, v in found["metrics"].items() if v is not None},
        check=_json(tags.get("olh.check")),
        labels=_labels(tags.get("olh.labels")),
    )


def one(name: str, version: int | None = None) -> Trained:
    if not ml.NAME_RE.fullmatch(name):
        raise ValueError("model must be the name of a trained model; see list_trained_models")
    try:
        found = pick(ml.model_summary(ml.MlflowRest(), name), version)
    except HTTPException as e:
        if e.status_code == 404:
            raise LookupError(f"there is no trained model {name!r}; see list_trained_models") from None
        raise ValueError(str(e.detail)) from None
    if found is None:
        what = f"version {version} of {name}" if version is not None else name
        raise LookupError(f"{what} cannot be asked: it is not ready, or was not trained on a table of the lakehouse")
    return found


def every(limit: int = 50) -> list[Trained]:
    rest = ml.MlflowRest()
    names = sorted(m["name"] for m in rest.registered_models())[:limit]
    return [t for n in names if (t := pick(ml.model_summary(rest, n)))]


_seen: tuple[float, list[Trained]] = (0.0, [])


def known() -> list[Trained]:
    """For the instructions of the assistant: a little old at worst, and empty when there is no answer from MLflow."""
    global _seen
    if not get_settings().mlflow_tracking_uri:
        return []
    at, found = _seen
    if not at or time.monotonic() - at > KNOWN_FOR:
        try:
            found = every()
        except HTTPException as e:
            log.info("The assistant does without the trained models: %s", e.detail)
            found = []
        _seen = (time.monotonic(), found)
    return found


def how_good(t: Trained) -> str:
    m = t.metrics
    if t.labels and "test_accuracy" in m:
        usual = f"always saying the most common label is right for {m.get('test_most_common', 0):.0%}"
        return f"On later rows, which it had not seen, it was right for {m['test_accuracy']:.0%}; {usual}."
    if t.yes_no and "test_auc" in m:
        said = f"put the right one first in {m['test_auc']:.0%} of pairs of a yes and a no, where guessing gives 50%"
        return f"On later rows, which it had not seen, it {said}."
    if "test_r2" in m:
        if m["test_r2"] <= 0:
            return "On later rows, which it had not seen, it was no better than always giving the average."
        off = f", and was typically off by {_figure(m['test_rmse'])}" if "test_rmse" in m else ""
        return f"On later rows, which it had not seen, it explained {m['test_r2']:.0%} of the differences{off}."
    return "How good it is was not recorded."


def overview(t: Trained) -> dict[str, Any]:
    return {
        "model": t.name,
        "version": t.version,
        "promoted": t.promoted,
        "predicts": t.predicts,
        "learned_from": t.table + (f" where {t.where}" if t.where else ""),
        "inputs": list(t.inputs),
        "how_good": how_good(t),
        "last_check": {k: t.check[k] for k in ("status", "advice", "checked_at") if k in t.check} or None,
    }


def alerts() -> list[dict[str, Any]]:
    """For Home: the models in use that no longer do what they did, or that a newer version beats (ADR-0179)."""
    say = {"worse": ("warning", "does worse on new rows"), "challenger better": ("info", "has a better version")}
    found = []
    for t in known():
        if t.check.get("status") in say:
            level, what = say[t.check["status"]]
            text = f"Model {t.name} {what}: {t.check.get('advice', '')}".rstrip(": ")
            found.append({"level": level, "message": text[:300], "at": t.check.get("checked_at"), "link": "/models"})
    return found


def for_prompt(t: Trained) -> str:
    return f"{t.name}: {t.predicts}, for a row of {t.table}. Inputs: {', '.join(t.inputs)}"


def reader(p: Principal) -> Read:
    def read(sql: str) -> tuple[list[dict[str, str]], list[list[Any]]]:
        try:
            got = query_service().execute(sql, "read", 1000, principal=p)
        except (SqlRejected, TimeoutError) as e:
            raise ValueError(str(e)) from None
        except duckdb.Error as e:
            raise ValueError(str(e).split("\n\nLINE")[0][:500]) from None
        return got.columns, got.rows

    return read


def predictor(t: Trained) -> Predict:
    try:
        from openlakehouse_ml.serving import ServingError, model_server
    except ImportError:  # pragma: no cover — the API image always ships the ML package
        raise ValueError("Model serving is not installed") from None

    def predict(rows: list[dict[str, Any]]) -> list[Any]:
        try:
            got = model_server().predict(t.name, version=t.version, instances=rows)
        except ServingError as e:
            raise ValueError(str(e)) from None
        return [r.get("probabilities", r["prediction"]) for r in got["predictions"]]

    return predict


# --- the rows it learned from ----------------------------------------------------------------------------------


def _q(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _from(t: Trained, *more: str) -> str:
    kept = [f"({x})" for x in (t.where, *more) if x]
    return f"FROM lakehouse.{t.table}" + (f" WHERE {' AND '.join(kept)}" if kept else "")


def _plain(v: Any) -> Any:
    """As the model gets it."""
    if isinstance(v, (bool, Decimal)):
        return float(v)
    if isinstance(v, float) and v != v:
        return None
    return v if v is None or isinstance(v, (int, float, str)) else str(v)


def _kinds(columns: list[dict[str, str]]) -> dict[str, str]:
    def kind(type_: str) -> str:
        low = type_.lower()
        return "text" if low.startswith(("varchar", "string")) else "yes_no" if low.startswith("bool") else "number"

    return {c["name"]: kind(c["type"]) for c in columns}


def sample(t: Trained, read: Read) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """The kind of each input, and real rows. The same ones each time, so that the same question has one answer."""
    names = ", ".join(_q(c) for c in t.inputs)
    columns, rows = read(
        f"SELECT {names} FROM (SELECT {names}, row_number() OVER () AS olh_row {_from(t)}) "
        f"ORDER BY hash(olh_row) LIMIT {ROWS}"
    )
    if not rows:
        raise ValueError(f"{t.table} has no rows that you may read, so {t.name} cannot be asked")
    return _kinds(columns), [dict(zip(t.inputs, map(_plain, r), strict=True)) for r in rows]


def _values(t: Trained, column: str, read: Read) -> list[str]:
    c = _q(column)
    _, rows = read(f"SELECT {c}, count(*) {_from(t, f'{c} IS NOT NULL')} GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 1000")
    return [str(r[0]) for r in rows]


def inputs(t: Trained, read: Read) -> list[dict[str, Any]]:
    """What a form for one case needs: the common values of each text, and where the numbers lie."""
    kinds, _ = sample(t, read)
    numbers = [c for c in t.inputs if kinds[c] == "number"]
    spread: dict[str, list[Any]] = {}
    if numbers:
        parts = ", ".join(f"quantile_cont(CAST({_q(c)} AS DOUBLE), [0.05, 0.5, 0.95])" for c in numbers)
        _, rows = read(f"SELECT {parts} {_from(t)}")
        spread = {c: list(v) for c, v in zip(numbers, rows[0], strict=True) if v is not None}
    out = []
    for c in t.inputs:
        item: dict[str, Any] = {"name": c, "kind": kinds[c]}
        if kinds[c] == "text":
            item["values"] = _values(t, c, read)[:100]
        elif c in spread:
            item |= dict(zip(("low", "typical", "high"), spread[c], strict=True))
        out.append(item)
    return out


# --- one case --------------------------------------------------------------------------------------------------


def _number(name: str, v: Any) -> float:
    if isinstance(v, str):
        try:
            v = float(v.replace(",", "").strip().lstrip("$").rstrip("%"))
        except ValueError:
            raise ValueError(f"{name} must be a number, not {v!r}") from None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v != v or v in (float("inf"), float("-inf")):
        raise ValueError(f"{name} must be a number")
    return float(v)


def _yes_no(name: str, v: Any) -> float:
    said = str(v).strip().lower()
    if said in YES or said in NO:
        return float(said in YES)
    raise ValueError(f"{name} must be yes or no")


def _text(t: Trained, name: str, v: Any, read: Read) -> str:
    """The value as the table spells it. A model answers any text, but learned nothing about one it has never seen."""
    there = _values(t, name, read)
    said = str(v).strip()
    same = [x for x in there if x == said] or [x for x in there if x.lower() == said.lower()]
    if same:
        return same[0]
    near = [x for x in there if len(said) > 2 and said.lower() in x.lower()] or there
    more = f" and {len(near) - SHOWN_VALUES} more" if len(near) > SHOWN_VALUES else ""
    raise ValueError(
        f"{t.name} has never seen {name} {said!r}. Use the one that is meant of these, or leave {name} out: "
        f"{', '.join(near[:SHOWN_VALUES])}{more}"
    )


def _given(t: Trained, case: dict[str, Any], kinds: dict[str, str], read: Read) -> dict[str, Any]:
    names = {c.lower(): c for c in t.inputs}
    out = {}
    for said, v in case.items():
        name = names.get(str(said).strip().lower())
        if name is None:
            why = "is what it predicts" if str(said).lower() == t.target.lower() else "is no input"
            raise ValueError(f"{said} {why}. The inputs of {t.name}: {', '.join(t.inputs)}")
        if v is None or v == "":
            continue  # not known
        if kinds[name] == "text":
            out[name] = _text(t, name, v, read)
        else:
            out[name] = _yes_no(name, v) if kinds[name] == "yes_no" else _number(name, v)
    if not out:
        raise ValueError(f"say something about the case. The inputs of {t.name}: {', '.join(t.inputs)}")
    return out


def _outside(t: Trained, given: dict[str, Any], kinds: dict[str, str], read: Read) -> list[str]:
    """Numbers beyond all that the model has learned from: there it can only guess."""
    numbers = [c for c in given if kinds[c] == "number"]
    if not numbers:
        return []
    parts = ", ".join(f"min(CAST({_q(c)} AS DOUBLE)), max(CAST({_q(c)} AS DOUBLE))" for c in numbers)
    _, rows = read(f"SELECT {parts} {_from(t)}")
    out = []
    for i, c in enumerate(numbers):
        low, high = rows[0][2 * i : 2 * i + 2]
        if low is not None and not low <= given[c] <= high:
            out.append(f"{c} is outside what the model has seen, {_figure(low)} to {_figure(high)}")
    return out


def _figure(v: float) -> str:
    return f"{v:,.0f}" if abs(v) >= 1000 or float(v).is_integer() else f"{v:,.3g}"


def _say(t: Trained, v: float, change: bool = False) -> str:
    sign = "+" if change and v > 0 else ""
    if t.yes_no or t.labels:
        return f"{sign}{v * 100:.1f}" + (" points" if change else "%")
    return f"{sign}{_figure(v)}"


def _shown(kind: str, v: Any) -> Any:
    """For people."""
    if kind == "yes_no":
        return "yes" if v else "no"
    return _figure(v) if kind == "number" else v


def ask(t: Trained, case: dict[str, Any], read: Read, predict: Predict) -> dict[str, Any]:
    kinds, rows = sample(t, read)
    given = _given(t, case, kinds, read)
    unknown = [c for c in t.inputs if c not in given]

    def with_(known: dict[str, Any]) -> list[dict[str, Any]]:
        if len(known) == len(t.inputs):
            return [dict(known)]
        return [{**r, **known} for r in rows]

    weighed = list(given)[:MOST_EFFECTS]
    asked = [with_(given), with_({}), *(with_({k: v for k, v in given.items() if k != c}) for c in weighed)]
    flat = [r for part in asked for r in part]
    said: list[Any] = []
    for i in range(0, len(flat), MOST_AT_ONCE):
        said += predict(flat[i : i + MOST_AT_ONCE])
    predicts, label, chances = t.predicts, None, []
    if t.labels:  # the rest is about the most likely label of the case
        mine = said[: len(asked[0])]
        by = {x: sum(float(c[x]) for c in mine) / len(mine) for x in t.labels}
        chances = [{"label": x, "chance": c} for x, c in sorted(by.items(), key=lambda kv: -kv[1])]
        label = chances[0]["label"]
        predicts = f"the chance that {t.target} is {label}"
    answers = [float(x if label is None else x[label]) for x in said]
    parts, at = [], 0
    for part in asked:
        parts.append(answers[at : at + len(part)])
        at += len(part)
    mean = [sum(p) / len(p) for p in parts]
    answer, usual = mean[0], mean[1]
    without = dict(zip(weighed, mean[2:], strict=True))
    effects = [{"input": c, "value": _shown(kinds[c], given[c]), "change": answer - m} for c, m in without.items()]
    effects.sort(key=lambda e: -abs(e["change"]))
    ordered = sorted(parts[0])
    low, high = (ordered[int(q * (len(ordered) - 1))] for q in (0.1, 0.9))
    notes = _outside(t, given, kinds, read)
    if not t.promoted:
        notes.append(f"nobody has promoted a version of {t.name}, so its newest, {t.version}, answers")
    if t.check.get("status") == "worse":
        notes.append(f"when it was last checked on new rows it had become worse: {t.check.get('advice', '')}".rstrip())
    about = ", ".join(f"{e['input']} {e['value']}" for e in effects)
    summary = f"{t.name} says {_say(t, answer)} for {predicts}, with {about}. Usual is {_say(t, usual)}."
    if len(chances) > 1:
        rest = "; ".join(f"{c['label']} {_say(t, c['chance'])}" for c in chances[1:4])
        summary += f" Next come {rest}."
    if len(effects) > 1:
        moved = ", ".join(f"{e['input']} {_say(t, e['change'], True)}" for e in effects)
        summary += f" What each of them changed: {moved}."
    if unknown:
        summary += f" Not given: {', '.join(unknown)}. Depending on them it is {_say(t, low)} to {_say(t, high)}."
    summary += f" {how_good(t)}"
    summary += "".join(f" Note: {n}." if not n.endswith(".") else f" Note: {n}" for n in notes)
    return {
        "model": t.name,
        "version": t.version,
        "promoted": t.promoted,
        "predicts": predicts,
        "yes_no": t.yes_no or bool(t.labels),  # the answer is a chance
        "label": label,
        "chances": chances,
        "answer": answer,
        "usual": usual,
        "low": low if unknown else None,
        "high": high if unknown else None,
        "effects": effects,
        "not_given": unknown,
        "how_good": how_good(t),
        "notes": notes,
        "summary": summary,
    }
