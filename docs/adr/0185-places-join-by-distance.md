# 0185. Places join by distance

- Status: Accepted
- Date: 2026-12-27

## Context
Many tables have coordinates by now: measuring stations, airports, banks, weather locations, crashes, earthquakes and storms. They have no common column, so "how is the air at this airport" had no answer. A small model
tends to join them by the name of the city, which finds the wrong station or none, and nobody writes the formula for the distance on a sphere by heart.

## Decision
- **One function, `distance_km(latitude, longitude, latitude, longitude)`,** in every DuckDB session that runs the SQL of users: the editor, SQL models, metrics, dashboards, pipelines and the assistant. On Trino the same name
  is sent as its own `great_circle_distance`, which has the same arguments.
- A place that is not known gives no distance. `least()` in DuckDB leaves out an empty value, which first made an unknown place look 20,000 km away; a test keeps that from coming back.
- **A table with `latitude` and `longitude` says how to use it,** in what `describe_table` returns and in the list of tables for the SQL editor. The hint has the join on a band of latitudes, because comparing each row
  with each other row is 100 times slower (0.2 against 18 seconds for 5,000 by 50,000 places).
- **A distance from the differences of coordinates is noticed.** The small local model subtracted longitudes, as if the earth were flat, and said 4.0 in place of 3.1 kilometers. The assistant is told then to use the function,
  before it answers.
- An evaluation case with real airports and stations, where the closest station has not the closest name.

## Alternatives
- The spatial extension of DuckDB: polygons and indexes, but the engine is locked against more extensions, and its functions differ from those of Trino.
- A tool of its own for the assistant: one more tool for small models to choose from, and it could not be used in a dashboard or model.

## Consequences
- The earth is a sphere here: up to 0.5% off.
- `distance_km` is a name that a query cannot use for a function of its own. Columns can have that name.
- **Rollback:** go back to the version before. Saved queries and models that use the function fail then, nothing else.
