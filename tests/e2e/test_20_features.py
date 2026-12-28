"""Feature views and point-in-time training sets (ADR-0033) against the running stack.

Two views over the markets tables (Silver prices published a day late, Gold daily features), a training set built
by ``build_training_set`` on the Gold labels, checked row by row against an independent SQL as-of join, then used
by ``train_tabular``. Needs the Gold tables from ``test_01_slice`` (built here when run alone).
"""

from __future__ import annotations

import datetime as dt
import json

import pytest

FEATURES = "gld_markets.fct_daily_features"
PRICES = "slv_markets.ohlcv_daily"
PARAMS = {"symbols": 12, "start_date": "2024-01-01", "end_date": "2024-03-31"}


def sql(api, q: str) -> list[list]:
    return api.ok("POST", "/sql/execute", json={"sql": q, "engine": "duckdb"})["rows"]


def run_ok(api, pipeline: str, params: dict) -> dict:
    run = api.wait_run(api.ok("POST", f"/pipelines/{pipeline}/runs", json={"params": params})["id"], timeout=900)
    assert run["status"] == "succeeded", (pipeline, run.get("error"))
    return run


@pytest.fixture(scope="module", autouse=True)
def gold(users):
    if users["analyst"].get(f"/catalog/tables/{FEATURES.replace('.', '/')}").status_code != 200:
        run_ok(users["engineer"], "markets_medallion", PARAMS)


@pytest.fixture(scope="module")
def views(users, suffix):
    eng = users["engineer"]
    px, mom = f"e2e_px_{suffix}", f"e2e_mom_{suffix}"
    eng.ok(
        "POST",
        "/features/views",
        json={
            "name": px,
            "source_table": PRICES,
            "entity_column": "symbol",
            "time_column": "trade_date",
            "features": ["close"],
            "availability_lag_s": 86400,
            "description": "Silver rate, usable the next day",
        },
    )
    eng.ok(
        "POST",
        "/features/views",
        json={
            "name": mom,
            "source_table": FEATURES,
            "entity_column": "symbol",
            "time_column": "trade_date",
            "features": ["ret_1d", "ret_5d", "vol_20d"],
        },
    )
    yield px, mom
    for v in (px, mom):
        eng.delete(f"/features/views/{v}")


def test_roles_and_checks(users, views, suffix):
    px, _ = views
    body = {
        "name": f"e2e_bad_{suffix}",
        "source_table": FEATURES,
        "entity_column": "symbol",
        "time_column": "trade_date",
        "features": ["ret_1d"],
    }
    assert users["analyst"].post("/features/views", json=body).status_code == 403
    leaky = users["engineer"].post("/features/views", json={**body, "features": ["target_ret_fwd_5d"]})
    assert leaky.status_code == 422 and "label-like" in leaky.text
    missing = users["engineer"].post("/features/views", json={**body, "source_table": "gld_markets.nope"})
    assert missing.status_code == 422
    names = {v["name"] for v in users["viewer"].ok("GET", "/features/views")}
    assert set(views) <= names
    assert users["viewer"].get(f"/features/views/{px}/values", params={"entity": "X"}).status_code == 403


def test_lookup_matches_the_table(users, views):
    px, _ = views
    analyst = users["analyst"]
    symbol, day, close = sql(
        analyst,
        f"SELECT symbol, trade_date, close FROM lakehouse.{PRICES} ORDER BY symbol, trade_date LIMIT 1",
    )[0]
    day = dt.date.fromisoformat(str(day)[:10])

    def at(when: str) -> dict:
        return analyst.ok("GET", f"/features/views/{px}/values", params={"entity": symbol, "as_of": when})

    # The first day's close is published one day late: not visible on its own day, visible from the next midnight.
    assert at(f"{day}T12:00:00Z")["found"] is False
    got = at(f"{day + dt.timedelta(days=1)}T00:00:00Z")
    assert got["found"] is True and got["values"]["close"] == pytest.approx(close)
    assert got["event_time"].startswith(day.isoformat())


def test_training_set_is_point_in_time_correct(users, views, suffix):
    px, mom = views
    eng, analyst = users["engineer"], users["analyst"]
    name = f"e2e_ts_{suffix}"
    run = run_ok(
        eng,
        "build_training_set",
        {
            "name": name,
            "spine_table": FEATURES,
            "labels": "target_ret_fwd_5d",
            "feature_views": f"{px},{mom}",
        },
    )
    out = json.loads(run["steps"][-1]["message"])
    table = f"lakehouse.gld_ml.training_{name}"
    total = sql(analyst, f"SELECT count(*) FROM lakehouse.{FEATURES}")[0][0]
    assert out["rows"] == total and sql(analyst, f"SELECT count(*) FROM {table}")[0][0] == total
    assert set(out["sources"]) == {FEATURES, PRICES}
    # Independent check in SQL: the price used is the last one strictly before the label day (one-day lag) ...
    wrong_px = sql(
        analyst,
        f"""SELECT count(*) FROM {table} t
            WHERE t.{px}__close IS DISTINCT FROM (
                SELECT o.close FROM lakehouse.{PRICES} o
                WHERE o.symbol = t.symbol AND o.trade_date < t.trade_date
                ORDER BY o.trade_date DESC LIMIT 1)""",
    )[0][0]
    assert wrong_px == 0
    # ... never one from the label day or later ...
    assert sql(analyst, f"SELECT count(*) FROM {table} WHERE CAST({px}__as_of AS DATE) >= trade_date")[0][0] == 0
    # ... and a same-day feature (no lag) is the row's own value.
    wrong_mom = sql(
        analyst,
        f"""SELECT count(*) FROM {table} t JOIN lakehouse.{FEATURES} f USING (symbol, trade_date)
            WHERE t.{mom}__ret_5d IS DISTINCT FROM f.ret_5d
               OR t.target_ret_fwd_5d IS DISTINCT FROM f.target_ret_fwd_5d""",
    )[0][0]
    assert wrong_mom == 0
    listed = {s["name"]: s for s in analyst.ok("GET", "/features/training-sets")}
    assert listed[name]["definition"]["labels"] == ["target_ret_fwd_5d"]
    assert [v["name"] for v in listed[name]["definition"]["views"]] == [px, mom]

    # The training set feeds train_tabular directly.
    run = run_ok(
        eng,
        "train_tabular",
        {
            "feature_table": f"gld_ml.training_{name}",
            "model_family": "sklearn-linear",
            "model_name": f"e2e_fs_{suffix}",
            "embargo": 5,
            "register": False,
        },
    )
    assert json.loads(run["steps"][-1]["message"])["feature_table"] == f"gld_ml.training_{name}"
    logs = [line["message"] for line in eng.ok("GET", f"/pipelines/runs/{run['id']}/logs")]
    chosen = next(m.split("features:")[-1] for m in logs if "features:" in m)
    # The view's features are the inputs; the label and the as-of timestamps are not.
    assert f"'{mom}__ret_1d'" in chosen and "target_" not in chosen and "__as_of" not in chosen


def test_a_model_answers_from_the_online_store(users, views, suffix):
    """ADR-0258: the newest values of each entity, read by key, and the same prediction as from the values by hand."""
    px, mom = views
    eng, analyst = users["engineer"], users["analyst"]
    refused = analyst.post("/features/online", json={"views": [px], "entities": ["X"]})
    assert refused.status_code == 409 and "publish_features" in refused.text
    first = run_ok(eng, "publish_features", {"feature_views": f"{px},{mom}"})
    done = json.loads(first["steps"][-1]["message"])
    newest = sql(
        analyst,
        f"SELECT symbol, arg_max(close, trade_date) FROM lakehouse.{PRICES} GROUP BY 1 ORDER BY 1",
    )
    assert done[px] == {"entities": len(newest), "changed": len(newest)}
    symbols = [s for s, _ in newest[:5]]
    got = analyst.ok("POST", "/features/online", json={"views": [px, mom], "entities": symbols})
    assert [r["values"][f"{px}__close"] for r in got["rows"]] == pytest.approx([c for _, c in newest[:5]])
    again = json.loads(run_ok(eng, "publish_features", {})["steps"][-1]["message"])
    assert again[px]["changed"] == 0

    name, model = f"e2e_on_{suffix}", f"e2e_online_{suffix}"
    run_ok(
        eng,
        "build_training_set",
        {"name": name, "spine_table": FEATURES, "labels": "target_ret_fwd_5d", "feature_views": f"{px},{mom}"},
    )
    run_ok(
        eng,
        "train_tabular",
        {
            "feature_table": f"gld_ml.training_{name}",
            "model_family": "sklearn-linear",
            "model_name": model,
            "embargo": 5,
        },
    )
    path = f"/ml/models/{model}/predict"
    served = analyst.ok("POST", path, json={"version": 1, "lookup": {"entities": symbols, "online": True}})
    by_hand = analyst.ok("POST", path, json={"version": 1, "instances": [r["values"] for r in got["rows"]]})
    assert [r["symbol"] for r in served["predictions"]] == symbols
    assert [r["prediction"] for r in served["predictions"]] == [r["prediction"] for r in by_hand["predictions"]]

    assert eng.delete(f"/features/views/{px}/online").status_code == 204
    assert analyst.post(path, json={"version": 1, "lookup": {"entities": symbols, "online": True}}).status_code == 409
