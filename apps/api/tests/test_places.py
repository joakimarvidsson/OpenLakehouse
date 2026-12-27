"""Places join by distance (ADR-0185): the SQL function, the same on Trino, and what the assistant is told."""

from __future__ import annotations

import pytest
from openlakehouse import asked, assistant, evals, joins
from openlakehouse.lakehouse import trino_engine
from openlakehouse.lakehouse.query import check_allowed, connect


@pytest.mark.parametrize(
    ("a", "b", "km"),
    [
        ((59.3293, 18.0686), (40.7128, -74.0060), 6320),  # Stockholm to New York
        ((40.78886, -111.979866), (40.77714, -111.94585), 3.15),  # the airport of Salt Lake City to a station
        ((51.88, 179.9), (51.88, -179.9), 13.7),  # over the date line
        ((0, 0), (0, 180), 20015),
        ((90, 0), (-90, 77), 20015),
        ((45, 10), (45, 10), 0),
    ],
)
def test_the_distance_of_two_places(a, b, km):
    con = connect()
    ((there, back),) = con.execute(
        "SELECT distance_km($a, $b, $c, $d), distance_km($c, $d, $a, $b)", {"a": a[0], "b": a[1], "c": b[0], "d": b[1]}
    ).fetchall()
    assert there == pytest.approx(km, rel=0.005) and back == pytest.approx(there)


def test_a_place_that_is_not_known_has_no_distance():
    con = connect()
    assert con.execute("SELECT distance_km(NULL, 1, 2, 3), distance_km(1, 2, 3, NULL)").fetchall() == [(None, None)]


def test_opposite_places_never_fail():
    """Rounding can put them a little beyond half the earth, of which there is no arc sine."""
    con = connect()
    ((rows, most),) = con.execute(
        "SELECT count(*), max(distance_km(a, o, -a, o - 180)) FROM (SELECT random() * 90 AS a, random() * 180 AS o "
        "FROM range(200000))"
    ).fetchall()
    assert rows == 200_000 and most == pytest.approx(20015.1, abs=0.1)


def test_trino_calls_it_by_its_own_name():
    sql = "SELECT Distance_KM(a.latitude, 1, 2, 3), 'distance_km(' AS distance_km FROM lakehouse.gld_air.dim_station a"
    kind, sent = trino_engine.check_trino(sql, "read")
    assert kind == "select" and sent == sql.replace("Distance_KM(", "great_circle_distance(")
    assert check_allowed(sql, "read") == "select"
    _, written = trino_engine.check_trino(f"CREATE TABLE lakehouse.sbx_me.t AS {sql}", "write")
    assert "great_circle_distance(a.latitude" in written and "'distance_km('" in written


def test_only_tables_with_places_say_so():
    assert joins.places(["latitude", "city"]) is None
    assert "distance_km" in (joins.places(["Latitude", "Longitude", "city"]) or "")
    lake = evals.Lake(places=True)
    station = lake.describe_table(None, {"namespace": "gld_air", "table": "dim_station"})
    assert "distance_km" in station["places"]
    assert "places" not in lake.describe_table(None, {"namespace": "gld_sales", "table": "fct_orders"})


def test_the_sql_editor_hears_about_it_once():
    def table(name, *columns):
        return assistant.TableContext("gld_x", name, [(c, "double") for c in columns])

    with_places = assistant._schema_block([table("a", "latitude", "longitude"), table("b", "latitude", "longitude")])
    assert with_places.count("distance_km(") == 1 and "In lakehouse.gld_x.a and lakehouse.gld_x.b" in with_places
    assert "distance_km" not in assistant._schema_block([table("c", "amount")])


def test_the_case_of_the_evaluation_has_the_answer_it_expects():
    lake = evals.Lake(places=True)
    out = lake.run_sql(
        None,
        {
            "sql": "SELECT s.name, round(distance_km(a.latitude, a.longitude, s.latitude, s.longitude), 1) AS km "
            "FROM lakehouse.gld_flights.dim_airport a JOIN lakehouse.gld_air.dim_station s "
            "ON s.latitude BETWEEN a.latitude - 1 AND a.latitude + 1 WHERE a.airport_code = 'SLC' ORDER BY km LIMIT 1"
        },
    )
    assert [tuple(r) for r in out["rows"]] == [("Utah Technical Center", 3.1)]
    said = {"steps": [{"tool": "run_sql", "ok": True}], "answer": "Utah Technical Center, 3.1 km away."}
    assert evals._nearest(said, lake) is None
    assert evals._nearest(said | {"answer": "ROSE PARK, 4.1 km away."}, lake)


@pytest.mark.parametrize(
    ("sql", "noticed"),
    [
        (
            "SELECT sqrt(pow((s.latitude - a.latitude) * 9, 2) + pow((s.longitude - a.longitude) * 9, 2)) FROM s, a",
            True,
        ),
        (
            "SELECT s.name FROM s, a ORDER BY abs(s.latitude - a.latitude) + abs(s.longitude - a.longitude) LIMIT 1",
            True,
        ),
        ("SELECT min(distance_km(s.latitude, s.longitude, a.latitude, a.longitude)) FROM s, a", False),
        ("SELECT s.name FROM s, a WHERE s.longitude BETWEEN a.longitude - 1 AND a.longitude + 1", False),
        ("SELECT acos(cos(radians(s.latitude)) * cos(radians(s.longitude - a.longitude))) FROM s, a", False),
    ],
)
def test_a_distance_from_degrees_is_noticed(sql, noticed):
    """A small model did this, and said 4.0 km in place of 3.1."""
    note = asked.missed("Which station is closest to the airport?", sql, lambda ns, table: [])
    assert ("distance_km(a.latitude, a.longitude, s.latitude, s.longitude)" in note) == noticed == bool(note)
