"""Define a metric on a real table, ask for it, change it and go back (ADR-0096)."""

from __future__ import annotations

import datetime as dt

import pytest


@pytest.fixture(scope="module")
def metric(users, suffix):
    eng, ns, name = users["engineer"], f"sbx_metrics_{suffix}", f"revenue_{suffix}"

    def sql(text):
        eng.ok("POST", "/sql/execute", json={"sql": text})

    eng.ok("POST", "/catalog/namespaces", json={"name": ns})
    sql(
        f"CREATE TABLE lakehouse.{ns}.orders AS SELECT * FROM (VALUES"
        " (DATE '2026-01-05', 'SE', 'paid', 10.0::DOUBLE), (DATE '2026-02-03', 'SE', 'paid', 20.0),"
        " (DATE '2026-02-10', 'NO', 'paid', 5.0), (DATE '2026-02-11', 'NO', 'void', 99.0))"
        " t(day, country, status, amount)"
    )
    yield {
        "name": name,
        "description": "Paid orders",
        "table": f"{ns}.orders",
        "expression": "sum(amount)",
        "filter": "status = 'paid'",
        "time_column": "day",
        "dimensions": ["country"],
        "unit": "EUR",
    }
    eng.delete(f"/metric-definitions/{name}")
    sql(f"DROP TABLE IF EXISTS lakehouse.{ns}.orders")
    sql(f"DROP SCHEMA IF EXISTS lakehouse.{ns}")


def test_split_by_a_column_of_another_table(users, metric, suffix):  # ADR-0103
    eng, ana, ns = users["engineer"], users["analyst"], metric["table"].split(".")[0]
    name, table = f"by_region_{suffix}", f"{ns}.countries"
    rows = "(VALUES ('SE', 'North'), ('DE', 'Central'))"
    eng.ok(
        "POST", "/sql/execute", json={"sql": f"CREATE TABLE lakehouse.{table} AS SELECT * FROM {rows} t(code, region)"}
    )
    lookup = {"table": table, "on": "country", "key": "code", "columns": ["region"]}
    try:
        eng.ok("POST", "/metric-definitions", json={**metric, "name": name, "lookups": [lookup]})
        out = ana.ok("POST", f"/metric-definitions/{name}/query", json={"by": ["region"]})
        assert out["rows"] == [["North", 30.0], [None, 5.0]]  # no order is lost or counted twice
        used = ana.ok("GET", f"/catalog/tables/{ns}/countries/usage?column=region")["used_by"]
        assert [u["name"] for u in used] == [name]
        eng.ok("POST", "/sql/execute", json={"sql": f"INSERT INTO lakehouse.{table} VALUES ('SE', 'North')"})
        assert ana.ok("POST", f"/metric-definitions/{name}/query", json={"by": ["region"]})["rows"] == out["rows"]
        r = eng.post("/metric-definitions", json={**metric, "name": f"{name}_2", "lookups": [lookup]})
        assert r.status_code == 422 and "not unique" in r.json()["detail"]
    finally:
        eng.delete(f"/metric-definitions/{name}")
        eng.post("/sql/execute", json={"sql": f"DROP TABLE IF EXISTS lakehouse.{table}"})


def test_which_groups_made_a_metric_change(users, metric, suffix):  # ADR-0104
    eng, ana, name = users["engineer"], users["analyst"], f"why_{suffix}"
    eng.ok("POST", "/metric-definitions", json={**metric, "name": name})
    try:
        asked = {"since": "2026-02-01", "until": "2026-03-01"}
        out = ana.ok("POST", f"/metric-definitions/{name}/explain", json=asked)
        assert (out["before"]["value"], out["after"]["value"], out["change"]) == (10, 25, 15)
        rows = {r["value"]: r["change"] for r in out["dimensions"][0]["rows"]}
        assert out["adds_up"] and rows == {"SE": 10, "NO": 5}
        assert users["viewer"].post(f"/metric-definitions/{name}/explain", json=asked).status_code == 403
    finally:
        eng.delete(f"/metric-definitions/{name}")


def test_an_alert_says_which_groups_made_the_difference(users, metric, suffix):  # ADR-0105
    eng, ana, name = users["engineer"], users["analyst"], f"recent_{suffix}"
    table = f"{metric['table'].split('.')[0]}.recent"
    rows = "(VALUES (2, 'SE', 100), (2, 'NO', 50), (1, 'SE', 40), (1, 'NO', 55)) t(ago, country, amount)"
    days = f"SELECT CAST(now() AT TIME ZONE 'UTC' AS DATE) - ago AS day, country, amount FROM {rows}"
    eng.ok("POST", "/sql/execute", json={"sql": f"CREATE TABLE lakehouse.{table} AS {days}"})
    alert = {"metric": name, "measure": "change_pct", "period": "day", "op": "below", "threshold": -10}
    made = None
    try:
        eng.ok("POST", "/metric-definitions", json={**metric, "name": name, "table": table, "filter": ""})
        made = ana.ok("POST", "/metric-alerts", json=alert)
        assert (made["state"], made["value"], made["why"]["by"]) == ("alert", 95, "country")
        assert [(r["value"], r["change"]) for r in made["why"]["rows"]] == [("SE", -60), ("NO", 5)]
    finally:
        if made:
            ana.ok("DELETE", f"/metric-alerts/{made['id']}")
        eng.delete(f"/metric-definitions/{name}")
        eng.post("/sql/execute", json={"sql": f"DROP TABLE IF EXISTS lakehouse.{table}"})


def test_an_alert_for_something_unusual(users, metric, suffix):  # ADR-0107
    eng, ana, name = users["engineer"], users["analyst"], f"usual_{suffix}"
    table = f"{metric['table'].split('.')[0]}.daily"
    # About 100 on this day of the week, 500 on the others, and 20 yesterday.
    days = (
        "SELECT CAST(now() AT TIME ZONE 'UTC' AS DATE) - CAST(ago AS INTEGER) AS day, 'SE' AS country,"
        " CASE WHEN ago = 1 THEN 20 WHEN ago % 7 = 1 THEN 95 + ago % 10 ELSE 500 END AS amount FROM range(1, 58) t(ago)"
    )
    eng.ok("POST", "/sql/execute", json={"sql": f"CREATE TABLE lakehouse.{table} AS {days}"})
    made = None
    try:
        eng.ok("POST", "/metric-definitions", json={**metric, "name": name, "table": table, "filter": ""})
        made = ana.ok("POST", "/metric-alerts", json={"metric": name, "measure": "unusual", "period": "day"})
        assert (made["state"], made["value"], made["usual"]["periods"]) == ("alert", 20, 8)
        assert 20 < made["usual"]["low"] < 100 < made["usual"]["high"] < 500
        found = ana.ok("GET", "/metric-definitions/review?period=day")["metrics"]  # ADR-0108
        mine = next(m for m in found if m["metric"] == name)
        assert mine["unusual"] and mine["value"] == 20 and mine["usual"] == made["usual"]
        nxt = ana.ok("POST", f"/metric-definitions/{name}/forecast", json={"period": "day", "periods": 7})  # ADR-0109
        assert len(nxt["forecast"]) == 7 and nxt["forecast"][0]["current"] and not nxt["late"]
        assert all(0 <= r["low"] <= r["value"] <= r["high"] for r in nxt["forecast"])
        eng = users["engineer"]  # ADR-0111
        old = next(m for m in eng.ok("GET", "/metric-definitions") if m["name"] == name)
        eng.ok("PUT", f"/metric-definitions/{name}", json={**old, "goal": {"period": "year", "value": 1}})
        goal = ana.ok("GET", f"/metric-definitions/{name}/goal")
        review = ana.ok("GET", "/metric-definitions/review?period=day")["summary"]
        if dt.datetime.now(dt.UTC).timetuple().tm_yday == 1:  # the newest day of the table is in the year before
            assert goal["status"] == "unknown" and not goal["so_far"], goal
            assert "Too early to say" in review
        else:
            assert goal["status"] == "reached" and goal["so_far"] > 1, goal
            # Nothing is expected for the end while it is further away than twice the history that a forecast
            # looks at (182 days): on 2 January, with data until the 1st.
            left = dt.date.fromisoformat(goal["until"]) - dt.date.fromisoformat(goal["data_until"])
            if left.days > 2 * 182:
                assert goal["expected"] is None, goal
            else:
                assert goal["expected"] >= goal["so_far"], goal
            assert "Reached" in review
    finally:
        if made:
            ana.ok("DELETE", f"/metric-alerts/{made['id']}")
        eng.delete(f"/metric-definitions/{name}")
        eng.post("/sql/execute", json={"sql": f"DROP TABLE IF EXISTS lakehouse.{table}"})


def test_define_ask_change_and_go_back(users, metric):
    eng, ana, url = users["engineer"], users["analyst"], f"/metric-definitions/{metric['name']}"
    assert ana.post("/metric-definitions", json=metric).status_code == 403
    r = eng.post("/metric-definitions", json={**metric, "expression": "amount"})
    assert r.status_code == 422 and "aggregate" in r.json()["detail"]
    eng.ok("POST", "/metric-definitions", json=metric)

    def rows(**q):
        return ana.ok("POST", f"{url}/query", json=q)["rows"]

    assert rows() == [[35.0]]
    assert rows(by=["country"]) == [["SE", 30.0], ["NO", 5.0]]
    assert [r[1] for r in rows(grain="month")] == [10.0, 25.0]
    assert rows(since="2026-02-01", filters=[{"column": "country", "value": "SE"}]) == [[20.0]]
    assert users["viewer"].post(f"{url}/query", json={}).status_code == 403

    ns, table = metric["table"].split(".")
    used = users["viewer"].ok("GET", f"/catalog/tables/{ns}/{table}/usage?column=status")["used_by"]
    assert [u["name"] for u in used] == [metric["name"]]

    widget = {"title": "Revenue", "metric": {"name": metric["name"]}, "chart": {"type": "kpi", "y": [metric["name"]]}}
    board = ana.ok("POST", "/dashboards", json={"name": f"Metrics {metric['name']}", "widgets": [widget]})

    def shown():
        (out,) = ana.ok("POST", f"/dashboards/{board['id']}/refresh", json={"force": False})["results"].values()
        return out["rows"]

    assert shown() == [[35.0]]

    eng.ok("PUT", url, json={**metric, "filter": ""})
    assert rows() == [[134.0]] and shown() == [[134.0]]
    (before,) = eng.ok("GET", f"{url}/versions")
    eng.ok("POST", f"{url}/versions/{before['id']}/restore")
    assert rows() == [[35.0]] and shown() == [[35.0]]
    ana.ok("DELETE", f"/dashboards/{board['id']}")


def test_an_alert_says_what_the_metric_is_now(users, metric):
    eng, ana = users["engineer"], users["analyst"]
    eng.post("/metric-definitions", json=metric)  # there already when the test above ran
    alert = {"metric": metric["name"], "op": "below", "threshold": 40, "cron": "0 7 * * *"}
    made = ana.ok("POST", "/metric-alerts", json=alert)
    try:
        assert (made["value"], made["state"]) == (35.0, "alert")
        assert ana.ok("GET", "/metric-alerts/active")["count"] == 1
        assert eng.get(f"/metric-alerts/{made['id']}").status_code in (404, 405)
        assert ana.ok("POST", f"/metric-alerts/{made['id']}/check")["checked_at"] >= made["checked_at"]
    finally:
        ana.ok("DELETE", f"/metric-alerts/{made['id']}")
