# 0020. Native dashboards: SQL widgets refreshed with the viewer's role, ECharts rendering

- Status: Accepted
- Date: 2026-10-11
- Refines: ADR-0005 (engines), ADR-0006 (React UI), ADR-0014 (catalog-enforced access), ADR-0015 (lite scheduler)

## Context
Acceptance step 17 asks to "display results in a dashboard". The candidates were Apache Superset 6.1
(Apache-2.0, a full BI server: its own metadata DB, Celery workers, Redis, its own users/roles that would have
to be mapped to ours, its own SQL Lab and database connections that would need engine credentials) and a
native dashboard inside the workspace.

The platform's security model is that roles are enforced by the API and the catalog for every engine
(ADR-0014). Superset would query the engines with *its* connection credentials, so a dashboard author's
connection — not the viewer — would decide what a chart may read or write, and we would have to keep two
permission systems in sync. A native dashboard reuses the SQL service and its guard as-is.

## Decision
1. **Native dashboards in the control plane** (`apps/api/src/openlakehouse/dashboards.py`,
   `routers/dashboards.py`); Superset stays an optional future integration (full profile, after OIDC, M6), not built.
2. **Model** (Alembic `d5a7c9e1f3b4`): `dashboards` (name, description, project, typed `parameters`, layout,
   `cache_ttl_s`, optional `refresh_cron`/`refresh_timezone`, owner), `dashboard_widgets` (title, inline `sql`
   *or* `saved_query_id`, `engine` duckdb|trino, chart spec, grid position on 12 columns) and
   `dashboard_results` (one cached result per widget and parameter values: status ok|error|rejected, columns,
   rows ≤ `OLH_DASHBOARD_MAX_ROWS` = 5000, `refreshed_at`, `refreshed_by`, `refreshed_role`, `expires_at`).
3. **Roles**: viewer+ list and view dashboards and read cached results; analyst+ create dashboards and edit/delete their
   own; engineer+ edit/delete any. **Refresh is analyst+** — viewers cannot run SQL anywhere on
   the platform, so they see the last cached result (the UI hides Refresh/Edit for them, the API returns 403).
4. **A widget is one read-only `SELECT`.** Its SQL — inline, or the saved query's *current* SQL resolved at refresh
   time — is checked when the widget is saved and again on every refresh, with the refreshing user's access level
   and the engine's normal guard (`check_allowed` for DuckDB, `check_trino` for Trino). Writes (CTAS, INSERT, …)
   are rejected even for engineers; a rejected refresh is stored as `status=rejected` and audited as
   `dashboard.refresh` / `denied`. Widgets run **as the user who refreshes** (their role decides the catalog
   principal), never as the author.
5. **Parameters are typed** (`string`, `number`, `integer`, `date`, `boolean`; optional allowed `options`; strings
   ≤ 200 characters) and **bound by the engine**: widget SQL references `$name`; DuckDB receives named prepared
   parameters, Trino receives `?` placeholders (the `$name` tokens are rewritten with sqlglot's tokenizer, so a
   `$name` inside a string literal is not a parameter) and the values as client-side prepared-statement
   arguments. Values are never concatenated into SQL. Unknown parameter names and values that do not coerce to the
   declared type → 422.
6. **Cache**: a refresh stores results per (widget, parameter values) with a TTL (`cache_ttl_s`, default
   `OLH_DASHBOARD_CACHE_TTL_S` = 3600). `POST /dashboards/{id}/refresh` runs every widget (`force` defaults to true); with
   `force:false` it reuses unexpired results. The UI forces on the Refresh button and does a non-forced refresh when an analyst+ opens a dashboard with no
   cached result. Every role reads the same catalog today (reader/writer principals differ only in write rights),
   so results are not keyed by role; when per-user grants arrive (M6) the cache key must include the principal.
7. **Optional scheduled refresh**: `refresh_cron` + timezone; the lite scheduler tick refreshes due dashboards in a
   single background worker, **as the owner** if the owner is still an active analyst+ (otherwise it skips and
   records the error). Nothing is scheduled by default.
8. **Rendering**: Apache ECharts 6.1.0 (Apache-2.0; deps zrender 6.1.0 BSD-3-Clause, tslib 2.3.0 0BSD),
   tree-shaken to line/bar/scatter + grid/legend/tooltip + the canvas renderer. KPI and table widgets are plain
   React. The Dashboards route is lazy-loaded, so ECharts is only downloaded when that page opens (chunk
   562 KB, 189 KB gzip). Chosen over Recharts/Victory (smaller but SVG-only, weaker with thousands of points)
   and Plotly.js (MIT, ~3.5 MB minified) and Vega-Lite (BSD-3, larger runtime, Altair already covers it in
   notebooks). Colours follow a validated eight-slot categorical palette (separate light/dark steps, no hue
   cycling: series beyond eight are not drawn and the widget says so; the table toggle shows all rows).
9. **Template on demand only**: `POST /dashboard-templates/markets-overview` creates the "Markets overview"
   dashboard (four KPIs, close price by symbol, cross-sectional daily-return distribution, volatility table;
   parameters start/end date and symbol) for the caller. Nothing is seeded at start-up.

## Consequences
- One permission system: a dashboard can never read or write more than the person refreshing it.
- Viewers depend on someone (or a schedule) having refreshed; the page shows "Refreshed <when>" and who refreshed.
- Large results are capped at 5000 rows per widget (`truncated` flag shown).
- Cached results are visible to every viewer of the dashboard; acceptable while all roles read the same tables,
  revisit with row/column security (M6).
- Superset/Grafana-style ad-hoc exploration is out of scope; the SQL editor covers it.

## Tests
`apps/api/tests/test_dashboards.py` (validation, binding, injection, rejection at save/refresh, cache, schedule),
`apps/web/src/lib/charts.test.ts`, `apps/web/src/pages/Dashboards.test.tsx`,
`tests/e2e/test_09_dashboards_maintenance.py` (template refresh = direct SQL, RBAC, writes rejected, injection,
Trino widget in the full profile), `tests/browser/test_dashboards.py` (template renders drawn canvases, refresh,
widget built in the UI, viewer read-only).
