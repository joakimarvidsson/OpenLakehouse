import datetime as dt

import duckdb
import pandas as pd
import pyarrow as pa
from openlakehouse.quality import run_checks
from openlakehouse_markets import synthetic
from openlakehouse_markets.pipeline import FEATURES_SQL
from openlakehouse_markets.rules import GOLD_FEATURES_CONTRACT, SILVER_CONTRACT


def clean_silver() -> pa.Table:
    raw = synthetic.generate(6, dt.date(2024, 1, 1), dt.date(2024, 3, 29), seed=3, corrupt=False)  # noqa: F841 — read by name in the SQL
    return duckdb.sql("""SELECT upper(symbol) AS symbol, CAST(date AS DATE) AS trade_date, open, high, low, close,
                                volume, upper(currency) AS currency FROM raw""").to_arrow_table()


def failures(schema, table) -> dict[str, int]:
    return {r.name: r.failures for r in run_checks(schema, table.to_pandas())[0] if r.failures}


def test_clean_synthetic_silver_satisfies_contract():
    assert failures(SILVER_CONTRACT, clean_silver()) == {}


def test_silver_contract_catches_bad_rows():
    df = clean_silver().to_pandas()
    df.loc[0, "high"] = df.loc[0, "low"] - 1
    df.loc[1, "currency"] = "XXX"
    df = pd.concat([df, df.iloc[[2]]], ignore_index=True)
    f = failures(SILVER_CONTRACT, pa.Table.from_pandas(df, preserve_index=False))
    assert f["high >= low"] >= 1
    assert f["currency: isin(allowed_values=['USD', 'EUR', 'GBP', 'SEK', 'JPY'])"] == 1
    assert f["unique (symbol, trade_date)"] == 2


def test_gold_features_satisfy_contract():
    silver = clean_silver()  # noqa: F841 — referenced by name in the SQL below
    feats = duckdb.sql(FEATURES_SQL.format(silver="silver")).to_arrow_table()
    assert feats.num_rows == clean_silver().num_rows
    assert failures(GOLD_FEATURES_CONTRACT, feats) == {}
