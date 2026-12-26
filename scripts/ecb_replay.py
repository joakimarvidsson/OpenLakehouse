"""Check duplicate delivery and time boundaries on recorded European Central Bank rates."""

import csv
import datetime as dt
import hashlib
import io
import json
import math
from itertools import groupby
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
from openlakehouse_markets.pipeline import CLASSIFY_SQL, FEATURES_SQL, GOOD_SQL
from openlakehouse_markets.source import parse

SOURCE = Path(__file__).resolve().parents[1] / "infra/compose/fixtures/ecb_rates.csv"


def same_history(left, right):
    if left.schema != right.schema or len(left) != len(right):
        return False
    for name in left.column_names:
        a, b = left[name], right[name]
        if name not in {"vol_20d", "sma_ratio_5_20"}:
            if not a.equals(b):
                return False
            continue
        # Window aggregates can change summation order when the partition grows.
        for x, y in zip(a.to_pylist(), b.to_pylist(), strict=True):
            if x is None and y is None:
                continue
            if x is None or y is None or not math.isclose(x, y, rel_tol=0, abs_tol=1e-12):
                return False
    return True


def verify_returns(silver, gold):
    """Check the SQL output against sorted, pre-feature observations for each currency."""
    if not gold.select(["symbol", "trade_date"]).equals(silver.select(["symbol", "trade_date"])):
        raise ValueError("Unexpected feature keys")
    if not gold["close"].equals(silver["close"]):
        raise ValueError("Gold quote differs from Silver")
    labels = iter(gold["target_ret_fwd_5d"].to_pylist())
    checked = 0
    for _, group in groupby(silver.select(["symbol", "close"]).to_pylist(), key=lambda r: r["symbol"]):
        prices = [row["close"] for row in group]
        for i, price in enumerate(prices):
            actual = next(labels)
            if i + 5 >= len(prices):
                if actual is not None:
                    raise ValueError("Premature forward return")
            elif actual is None or not math.isclose(actual, prices[i + 5] / price - 1, abs_tol=1e-12, rel_tol=0):
                raise ValueError("Incorrect five-session forward return")
            else:
                checked += 1
    return checked


def replay():
    raw = SOURCE.read_bytes()
    text = raw.decode("utf-8")
    records = parse(text)
    # Build an independent baseline before the application parser or SQL transforms.
    expected = sorted(
        (
            row["CURRENCY_DENOM"] + row["CURRENCY"],
            dt.date.fromisoformat(row["TIME_PERIOD"]),
            row["CURRENCY"],
            float(row["OBS_VALUE"]),
        )
        for row in csv.DictReader(io.StringIO(text))
    )
    if not records:
        raise ValueError("Empty ECB fixture")
    with duckdb.connect(config={"threads": 1}) as db:

        def refine(deliveries):
            db.register("batch", pa.Table.from_pylist(deliveries))
            db.register("classified", db.sql(CLASSIFY_SQL).to_arrow_table())
            return db.sql(GOOD_SQL).to_arrow_table().sort_by([("symbol", "ascending"), ("trade_date", "ascending")])

        def features(table):
            db.register("observations", table)
            result = db.sql(FEATURES_SQL.format(silver="observations")).to_arrow_table()
            for field in result.schema:
                if pa.types.is_floating(field.type) and pc.any(pc.invert(pc.is_finite(result[field.name]))).as_py():
                    raise ValueError(f"Non-finite Gold feature: {field.name}")
            return result

        # The two arrivals are a replay scenario, not ECB publication timestamps.
        first, second = [
            [dict(row, _batch_id=str(i), _ingested_at=dt.datetime(2024, 7, i, tzinfo=dt.UTC)) for row in records]
            for i in (1, 2)
        ]
        silver = refine(first)
        columns = ["symbol", "trade_date", "currency", "close"]
        observed = list(zip(*(silver[name].to_pylist() for name in columns), strict=True))
        if observed != expected:
            raise ValueError("Silver differs from recorded ECB source rates")
        repeated = refine(second[::-1] + first)
        if len(silver) != len(first) or not silver.select(columns).equals(repeated.select(columns)):
            raise ValueError("Unexpected change in accepted ECB observations")
        if set(repeated["_batch_id"].to_pylist()) != {"2"}:
            raise ValueError("Newest delivery did not win")
        gold = features(silver)
        if not gold.equals(features(repeated)):
            raise ValueError("Feature replay failed")
        cutoff = dt.date(2024, 3, 28)
        checked = verify_returns(silver, gold)
        earlier = silver.filter(pc.less_equal(silver["trade_date"], cutoff))
        prefix = features(earlier)
        verify_returns(earlier, prefix)
        past = gold.filter(pc.less_equal(gold["trade_date"], cutoff))
        label = "target_ret_fwd_5d"
        if not 0 < len(prefix) < len(gold) or not same_history(prefix.drop([label]), past.drop([label])):
            raise ValueError("Historical features changed after the cutoff")
        matured = prefix[label].null_count - past[label].null_count
    return {
        "source": "European Central Bank, euro foreign exchange reference rates",
        "fixture_sha256": hashlib.sha256(raw).hexdigest(),
        "currency_pairs": len(pc.unique(silver["symbol"])),
        "source_rates_verified": len(expected),
        "delivered_rows": len(first) + len(second),
        "unique_observations": len(silver),
        "gold_replay_equal": True,
        "cutoff": cutoff.isoformat(),
        "historical_rows_verified": len(prefix),
        "labels_matured": matured,
        "forward_returns_verified": checked,
    }


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))
