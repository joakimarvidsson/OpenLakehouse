"""The medallion on a few rows that were written by hand in the format of Numerai's files. Its terms do not allow
passing the data on, so none of it is here, and no test asks Numerai itself (ADR-0119)."""

from __future__ import annotations

import copy
import datetime as dt
import importlib.util
import json
import re
from pathlib import Path

import duckdb
import httpx
import pyarrow as pa
import pytest
from openlakehouse.lakehouse.tables import conform
from openlakehouse.pipelines.base import DataQualityError
from openlakehouse_ml.features import select_feature_columns
from openlakehouse_numerai import pipeline as mod
from openlakehouse_numerai.source import SourceError, Tournament
from pyiceberg.catalog.sql import SqlCatalog
from pyiceberg.schema import Schema
from pyiceberg.types import DoubleType, NestedField, StringType, TimestamptzType

ROOT = Path(__file__).parents[3]
_spec = importlib.util.spec_from_file_location("numerai_example", ROOT / "scripts/numerai_example.py")
example = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(example)
EXAMPLE = json.loads(example.EXAMPLE.read_text())
PARAMS = {"dates": 3, "feature_set": "small", "version": "v6.0"}
APPLE, TREE, OLD = "feature_round_apple", "feature_tall_tree", "feature_old_signal"


class Ctx:
    """Steps on a catalog in a folder. ``sql`` reads its tables with DuckDB."""

    pipeline = "numerai_medallion"

    def __init__(self, catalog, params):
        self.catalog, self.params, self.run_id = catalog, params, f"r{id(self)}"
        self.checks, self.edges = {}, []

    def sql(self, query):
        con = duckdb.connect()
        for name in set(re.findall(r"lakehouse\.(\w+\.\w+)", query)):
            con.register(name.replace(".", "__"), self.catalog.load_table(name).scan().to_arrow())
        return con.execute(re.sub(r"lakehouse\.(\w+)\.(\w+)", r"\1__\2", query)).to_arrow_table()

    def rows(self, query):
        return [tuple(r.values()) for r in self.sql(query).to_pylist()]

    def log(self, message, level="INFO"):
        pass

    def quality(self, table, check, passed, observed=None, expected=None, warn_only=False):
        self.checks[check] = bool(passed)
        return passed

    def lineage(self, sources, targets):
        self.edges.append((sources, targets))


def served(data, asked, whole=False):
    """Numerai's API and the store that its addresses point to."""

    def answer(request):
        if request.method == "POST":
            ask = json.loads(request.content)
            asked.append(ask["variables"]["filename"])
            return httpx.Response(200, json={"data": {"dataset": f"https://files/{asked[-1]}?key=1"}})
        name = request.url.path.rsplit("/", 1)[1]
        if name == "features.json":
            return httpx.Response(200, json=data["features"])
        body = example.parquet(data, name.removesuffix(".parquet"))
        if whole:
            return httpx.Response(200, content=body)
        first, last = request.headers["range"].removeprefix("bytes=").split("-")
        start = int(first) if first else max(0, len(body) - int(last))
        end = min(int(last) + 1, len(body)) if first else len(body)
        head = {"content-range": f"bytes {start}-{end - 1}/{len(body)}"}
        return httpx.Response(206, content=body[start:end], headers=head)

    return httpx.MockTransport(answer)


@pytest.fixture
def run(tmp_path, monkeypatch):
    cat = SqlCatalog("t", uri=f"sqlite:///{tmp_path}/c.db", warehouse=f"file://{tmp_path}/wh")

    def go(data=EXAMPLE, **params):
        asked = []
        monkeypatch.setattr(mod, "Tournament", lambda url, v: Tournament(url, v, served(data, asked), 0))
        ctx = Ctx(cat, {**PARAMS, **params})
        ctx.out, ctx.asked = [s.fn(ctx) for s in mod.medallion.steps], asked
        return ctx

    go.catalog = cat
    return go


@pytest.fixture
def data():
    return copy.deepcopy(EXAMPLE)


def test_the_example_files_hold_the_example_rows():
    for name in ("train", "validation", "live"):
        assert bytes.fromhex(EXAMPLE["files"][name]) == example.parquet(EXAMPLE, name), (
            "run: uv run python scripts/numerai_example.py"
        )


@pytest.mark.parametrize("tail", [8, 65_536])
def test_the_newest_dates_become_ranks_with_their_target(run, monkeypatch, tail):
    monkeypatch.setattr("openlakehouse_numerai.source.TAIL", tail)  # small: everything is read in ranges
    ctx = run()
    assert ctx.asked == ["v6.0/features.json", "v6.0/live.parquet", "v6.0/validation.parquet"]
    assert ctx.rows(
        f"SELECT id, data_type, {APPLE}, {TREE}, {OLD}, target FROM lakehouse.{mod.FEATURES} WHERE era = '2026-01-02'"
        " ORDER BY id"
    ) == [
        ("AAA US", "validation", 0.0, 0.0, 0.0, 0.25),
        ("BBB US", "validation", 0.5, 0.5, None, 0.5),  # Numerai has no value there
        ("CCC JP", "validation", 1.0, 1.0, 1.0, 0.75),
    ]
    assert ctx.rows(
        f"SELECT data_type, count(*), count(target), max(era) FROM lakehouse.{mod.FEATURES} GROUP BY 1 ORDER BY 1"
    ) == [("live", 3, 0, "2026-01-23"), ("validation", 9, 6, "2026-01-16")]
    names = [f.name for f in ctx.catalog.load_table(mod.FEATURES).schema().fields]
    assert names == ["id", "era", "data_type", APPLE, TREE, OLD, "target"]  # no text and nothing that was not asked for
    assert all(ctx.checks.values()), ctx.checks
    # What train_tabular uses as features: never the target, the ticker or the date.
    kinds = {f.name: str(f.type) for f in ctx.sql(f"SELECT * FROM lakehouse.{mod.FEATURES}").schema}
    assert select_feature_columns(kinds, target="target", exclude=["era", "id"]) == [APPLE, TREE, OLD]


def test_only_dates_without_a_target_are_downloaded_again(run, data):
    first = run()
    again = run()
    assert [c.out[0].rows_out for c in (first, again)] == [12, 6]  # the last validation date and the live one
    q = f"SELECT * FROM lakehouse.{mod.FEATURES} ORDER BY era, id"
    assert again.rows(q) == first.rows(q)
    # A week later: the targets are known, and the live date is part of the validation file.
    for r in data["rows"]["validation"]:
        r[-1] = 0.5 if r[-1] is None else r[-1]
    data["rows"]["validation"] += [[*r[:-1], None] for r in data["rows"]["live"]]
    data["rows"]["live"] = [[r[0], "2026-01-30", *r[2:]] for r in data["rows"]["live"]]
    later = run(data)
    assert later.rows(
        f"SELECT data_type, count(*), count(target) FROM lakehouse.{mod.FEATURES} GROUP BY 1 ORDER BY 1"
    ) == [("live", 3, 0), ("validation", 12, 9)]


def test_more_dates_come_from_the_training_file(run):
    ctx = run(dates=4)
    assert ctx.asked[-1] == "v6.0/train.parquet"
    assert ctx.rows(f"SELECT DISTINCT era FROM lakehouse.{mod.SILVER} WHERE data_type = 'train'") == [("2018-12-28",)]


def test_another_feature_set_loads_the_dates_again(run):
    run(feature_set="tiny")
    ctx = run()
    assert ctx.out[0].rows_out == 12
    assert ctx.rows(f"SELECT count({APPLE}), count({TREE}) FROM lakehouse.{mod.FEATURES}") == [(12, 12)]


def test_a_run_that_fails_leaves_gold_alone(run, data):
    gold = f"SELECT count(*), sum(target) FROM lakehouse.{mod.FEATURES}"
    before = run().rows(gold)
    data["rows"]["validation"][-1][-1] = 7.0
    with pytest.raises(DataQualityError, match="broke a rule"):
        run(data)
    with pytest.raises(ValueError, match=r"no feature set 'huge'. It has small, tiny"):
        run(feature_set="huge")
    assert Ctx(run.catalog, {}).rows(gold) == before


def test_unknown_answers_are_errors(monkeypatch):
    for r in (httpx.Response(200, json={"errors": ["no"]}), httpx.Response(200, text="<html>")):
        page = httpx.MockTransport(lambda _, r=r: r)
        with Tournament("https://x", "v6.0", page, 0) as numerai, pytest.raises(SourceError, match="has no file"):
            numerai.feature_set("small")
    # A store that ignores ranges would send many gigabytes.
    with Tournament("https://x", "v6.0", served(EXAMPLE, [], whole=True), 0) as numerai:
        with pytest.raises(SourceError, match="did not answer"):
            numerai.open("live.parquet")


@pytest.mark.parametrize("kind", [pa.date32(), pa.timestamp("ns"), pa.dictionary(pa.int32(), pa.string())])
def test_dates_can_have_other_types(kind):
    from openlakehouse_numerai.source import _days

    day = "2026-01-30" if pa.types.is_dictionary(kind) else dt.date(2026, 1, 30)
    column = pa.array([day]).cast(kind) if pa.types.is_dictionary(kind) else pa.array([day], pa.date32()).cast(kind)
    assert _days(pa.chunked_array([column])).to_pylist() == ["2026-01-30"]


def test_generated_rows_of_earlier_versions_go_away(run):
    """Tables as versions before 1.19 made them, with required made-up features."""
    now = dt.datetime(2026, 1, 1, tzinfo=dt.UTC)
    row = {"id": "n00001", "era": "0001", "data_type": "train", "feature_001": 0.25, "feature_002": 1.0, "target": 0.5}
    meta = {"_source": mod.GENERATED, "_batch_id": "b", "_ingested_at": now}
    for ident, columns, required in (
        (mod.BRONZE, {**row, **meta}, False),
        (mod.REJECTS, {**row, **meta, "_reject_reason": "invalid era"}, False),
        (mod.SILVER, {**row, "_batch_id": "b", "_ingested_at": now}, True),
        (mod.FEATURES, row, True),
    ):
        text = {k for k, v in columns.items() if isinstance(v, str)}
        kind = {k: StringType() if k in text else DoubleType() for k in columns} | {"_ingested_at": TimestamptzType()}
        optional = {"target", "_batch_id", "_ingested_at"}
        fields = [NestedField(i, k, kind[k], required=required and k not in optional) for i, k in enumerate(columns, 1)]
        run.catalog.create_namespace_if_not_exists(ident.split(".")[0])
        table = run.catalog.create_table(ident, Schema(*fields))
        table.append(conform(pa.Table.from_pylist([columns]), table))
    old = run.catalog.load_table(mod.SILVER).current_snapshot().snapshot_id

    ctx = run()
    for ident in (mod.BRONZE, mod.SILVER, mod.FEATURES):
        assert ctx.rows(f"SELECT count(*), min(era) FROM lakehouse.{ident}") == [(12, "2026-01-02")]
        assert not [f.name for f in ctx.catalog.load_table(ident).schema().fields if f.name.startswith("feature_0")]
    assert ctx.rows(f"SELECT count(*) FROM lakehouse.{mod.REJECTS}") == [(0,)]
    # The earlier version of the table is still there, for going back.
    before = run.catalog.load_table(mod.SILVER).scan(snapshot_id=old).to_arrow()
    assert before.num_rows == 1 and "feature_001" in before.column_names
