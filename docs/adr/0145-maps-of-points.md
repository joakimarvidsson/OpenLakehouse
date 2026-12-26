# 0145. Maps of points

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0133 (maps of countries), ADR-0142 (maps of states)

## Context
Three location dimensions have coordinates: weather stations, banks and capitals. ADR-0133 named points as a next step. A map of states says that Georgia lost many banks, and a map
of points says that they were around Atlanta.

## Decision
- **`places: points`** draws a circle for each row. The query has the columns `latitude` and `longitude`, which every location dimension with coordinates uses, `x` names the
  point, and `y` is its value. Without them, the widget says what is missing.
- The area of a circle grows with the value, the largest are drawn first, and values below zero are red. The smallest circle can still be pointed at.
- The ground is the map of countries with the states of the USA, from the packages that the app has already. No request goes to a map service.
- The map shows the part of the world around the points.
- A widget that the assistant drafts shows points when its query has both columns.
- The dashboards of weather and banks have such a map.

## Alternatives
- Settings for the two columns: one more thing to fill in, for names that are always the same.
- Clusters that open on a click: more to learn, and the largest circles tell the story already.

## Consequences
- Rows without coordinates are not drawn. The note under the map says how many, and the table has them.
- Many points at one place lie on top of each other.
- **Rollback:** an earlier version refuses or ignores `points`: change such widgets to bars, or delete them, before you go back.
