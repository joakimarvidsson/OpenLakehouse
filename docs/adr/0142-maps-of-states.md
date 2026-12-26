# 0142. Maps of the states of the USA

- Status: Accepted
- Date: 2026-12-26
- Builds on: ADR-0133 (maps of countries), ADR-0128 (company reports), ADR-0140 (banks)

## Context
Company reports and banks have the state in their location dimensions. Dashboards showed the 15 largest as bars. A map shows all of them, and which neighbours are alike.

## Decision
- **A map says what it colours**: `places` is `countries` (as before, also when it is missing) or `us_states`. It is a setting and not a guess from the values, because `CA` is
  Canada and California, and `DE` is Germany and Delaware.
- **The shapes come with the web app**: the Census Bureau's cartographic boundaries, in the public domain, from the package `us-atlas` (ISC). The file has Alaska and Hawaii below
  the other states, as American maps do. It is 31 kB compressed, and the browser loads it only for such a map.
- A state is found by its two letters, its name, or `US-CA`. Territories such as Puerto Rico are not in the file: the note under the map names them, and the table has them.
- The map always shows the whole country.
- In a widget that the assistant drafts, the name of the column decides: `state_code` makes a map of states.
- The dashboards of company reports and banks use it.

## Alternatives
- States in the map of the world: too small to see next to Russia.
- Counties: the banks have them, but 3,000 shapes are too many for a widget of half a page.

## Consequences
- **Rollback:** an earlier version ignores `places` and shows such a widget as a map of countries. Change it to bars, or delete it, before you go back.
