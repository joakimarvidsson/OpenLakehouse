from pathlib import Path

import duckdb
import pandas as pd
import pyarrow as pa
from openlakehouse.quality import run_checks
from openlakehouse_markets import source
from openlakehouse_markets.pipeline import CLASSIFY_SQL, FEATURES_SQL, GOOD_SQL
from openlakehouse_markets.rules import GOLD_FEATURES_CONTRACT, SILVER_CONTRACT

RATES = Path(__file__).parents[3] / "infra/compose/fixtures/ecb_rates.csv"


def clean_silver() -> pa.Table:
    batch = pa.Table.from_pylist(source.parse(RATES.read_text()))
    con = duckdb.connect()
    con.register("batch", batch.append_column("_ingested_at", pa.array([0] * len(batch))))
    con.execute(f"CREATE TABLE classified AS {CLASSIFY_SQL}")
    return con.execute(GOOD_SQL.replace("_batch_id, _ingested_at", "0 AS n")).to_arrow_table().drop(["n"])


def failures(schema, table) -> dict[str, int]:
    return {r.name: r.failures for r in run_checks(schema, table.to_pandas())[0] if r.failures}


def test_real_rates_satisfy_contract():
    assert failures(SILVER_CONTRACT, clean_silver()) == {}


def test_silver_contract_catches_bad_rows():
    df = clean_silver().to_pandas()
    df.loc[0, "symbol"] = "EURXYZ"
    df.loc[1, "currency"] = "XXX"
    df = pd.concat([df, df.iloc[[2]]], ignore_index=True)
    f = failures(SILVER_CONTRACT, pa.Table.from_pandas(df, preserve_index=False))
    assert f["symbol is EUR and the currency"] == 2
    assert next(n for k, n in f.items() if k.startswith("currency: isin")) == 1
    assert f["unique (symbol, trade_date)"] == 2


def test_gold_features_satisfy_contract():
    silver = clean_silver()  # noqa: F841 — referenced by name in the SQL below
    feats = duckdb.sql(FEATURES_SQL.format(silver="silver")).to_arrow_table()
    assert feats.num_rows == clean_silver().num_rows
    assert failures(GOLD_FEATURES_CONTRACT, feats) == {}
