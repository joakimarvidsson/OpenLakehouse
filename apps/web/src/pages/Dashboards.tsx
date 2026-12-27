import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type {
  ChartAggregation,
  ChartType,
  Dashboard,
  DashboardParam,
  DashboardResults,
  DashboardSummary,
  DashboardWidget,
  ExecuteResult,
  MetricGrain,
  WidgetIn,
  WidgetResult,
} from "../api/types";
import { WidgetChart } from "../components/Chart";
import { Deleted, History } from "../components/History";
import { Icon } from "../components/Icon";
import { Card, EmptyState, PageHeader, QueryView, StatusChip } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { suggestChart } from "../lib/charts";
import { fmtDate, fmtRelative } from "../lib/format";
import { chartOf, GRAINS, splitsOf } from "../lib/metrics";
import type { Places } from "../lib/worldMap";

const CHART_TYPES: { id: ChartType; label: string }[] = [
  { id: "table", label: "Table" },
  { id: "bar", label: "Bar" },
  { id: "line", label: "Line" },
  { id: "area", label: "Area" },
  { id: "scatter", label: "Scatter" },
  { id: "map", label: "Map" },
  { id: "kpi", label: "KPI (single number)" },
];
const PLACE_LABEL: Record<Places, string> = { countries: "Country (code or name)", us_states: "State (code or name)", us_counties: "County (code of five digits)", points: "Name of each point" };
const AGGREGATIONS: ChartAggregation[] = ["none", "sum", "avg", "min", "max", "count"];

// ------------------------------------------------------------------ parameters

export function initialParams(defs: DashboardParam[]): Record<string, unknown> {
  return Object.fromEntries(defs.map((d) => [d.name, d.default ?? (d.type === "boolean" ? false : "")]));
}

function ParamControls({
  defs,
  values,
  onChange,
}: {
  defs: DashboardParam[];
  values: Record<string, unknown>;
  onChange: (v: Record<string, unknown>) => void;
}) {
  if (defs.length === 0) return null;
  const set = (name: string, v: unknown) => onChange({ ...values, [name]: v });
  return (
    <div className="row-wrap dash-params" data-testid="dashboard-params">
      {defs.map((d) => {
        const v = values[d.name];
        const label = d.label || d.name;
        const testId = `dashboard-param-${d.name}`;
        if (d.options?.length) {
          return (
            <label key={d.name} className="field field-inline">
              <span>{label}</span>
              <select value={String(v ?? "")} onChange={(e) => set(d.name, e.target.value)} data-testid={testId}>
                {d.options.map((o) => (
                  <option key={String(o)} value={String(o)}>
                    {String(o)}
                  </option>
                ))}
              </select>
            </label>
          );
        }
        if (d.type === "boolean") {
          return (
            <label key={d.name} className="field field-inline">
              <input type="checkbox" checked={Boolean(v)} onChange={(e) => set(d.name, e.target.checked)} data-testid={testId} />
              <span>{label}</span>
            </label>
          );
        }
        return (
          <label key={d.name} className="field field-inline">
            <span>{label}</span>
            <input
              type={d.type === "date" ? "date" : d.type === "string" ? "text" : "number"}
              step={d.type === "integer" ? 1 : "any"}
              value={String(v ?? "")}
              maxLength={200}
              onChange={(e) =>
                set(d.name, d.type === "number" || d.type === "integer" ? (e.target.value === "" ? null : Number(e.target.value)) : e.target.value)
              }
              data-testid={testId}
            />
          </label>
        );
      })}
    </div>
  );
}

// ------------------------------------------------------------------ widget editor

interface Draft {
  title: string;
  source: "sql" | "saved" | "metric";
  sql: string;
  savedId: string;
  metric: string;
  by: string;
  grain: MetricGrain | "";
  since: string;
  until: string;
  engine: "duckdb" | "trino";
  type: ChartType;
  x: string;
  y: string;
  series: string;
  aggregation: ChartAggregation;
  places: Places;
  middle?: string;
  w: number;
  h: number;
}

const EMPTY: Draft = {
  title: "",
  source: "sql",
  sql: "",
  savedId: "",
  metric: "",
  by: "",
  grain: "",
  since: "",
  until: "",
  engine: "duckdb",
  type: "table",
  x: "",
  y: "",
  series: "",
  aggregation: "none",
  places: "countries",
  w: 6,
  h: 4,
};

export function draftToWidget(d: Draft, nextY: number): WidgetIn {
  const y = d.y
    .split(",")
    .map((s) => s.trim())
    .filter(Boolean);
  return {
    title: d.title.trim(),
    sql: d.source === "sql" ? d.sql : null,
    saved_query_id: d.source === "saved" ? d.savedId : null,
    metric:
      d.source === "metric"
        ? { name: d.metric, by: d.by ? [d.by] : [], grain: d.grain || null, since: d.since.trim() || null, until: d.until.trim() || null }
        : null,
    engine: d.source === "metric" ? "duckdb" : d.engine,
    chart: { type: d.type, x: d.x || null, y, series: (d.type !== "map" && d.series) || null, aggregation: d.aggregation, ...(d.type === "map" ? { places: d.places, ...(d.places !== "points" && d.middle?.trim() && Number.isFinite(Number(d.middle)) ? { middle: Number(d.middle) } : {}) } : {}) },
    position: { x: 0, y: nextY, w: d.w, h: d.type === "kpi" ? Math.min(d.h, 2) : d.h },
  };
}

function WidgetEditor({ dashboard, onDone }: { dashboard: Dashboard; onDone: () => void }) {
  const qc = useQueryClient();
  const [d, setD] = useState<Draft>(EMPTY);
  const [preview, setPreview] = useState<ExecuteResult | null>(null);
  const saved = useQuery({ queryKey: ["saved"], queryFn: api.saved });
  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD((p) => ({ ...p, [k]: v }));
  const metrics = useQuery({ queryKey: ["metrics"], queryFn: api.metrics });
  const metric = metrics.data?.find((m) => m.name === d.metric);
  /** The chart follows what is asked of the metric. It can still be changed below. */
  const setMetric = (change: Partial<Draft>) =>
    setD((p) => {
      const n = { ...p, ...change };
      const c = chartOf(n.metric, n.grain, n.by);
      return { ...n, type: c.type, x: c.x ?? "", y: n.metric, series: c.series ?? "", aggregation: "none", title: p.title || n.metric };
    });
  const sqlText = d.source === "sql" ? d.sql : (saved.data?.find((s) => String(s.id) === d.savedId)?.sql ?? "");
  const nextY = Math.max(0, ...dashboard.widgets.map((w) => w.position.y + w.position.h));

  const run = useMutation({
    // Preview with the default parameter values substituted client-side is not possible safely; run with
    // parameters left out only when the SQL has none.
    mutationFn: () => api.execute({ sql: sqlText, engine: d.engine, limit: 200 }),
    onSuccess: (r) => {
      setPreview(r);
      const s = suggestChart(r.columns);
      setD((p) => ({ ...p, x: p.x || s.x || "", y: p.y || s.y.join(","), series: p.series }));
    },
  });
  const save = useMutation({
    mutationFn: () => api.addWidget(dashboard.id, draftToWidget(d, nextY)),
    onSuccess: (updated) => {
      qc.setQueryData(["dashboard", dashboard.id], updated);
      setD(EMPTY);
      setPreview(null);
      onDone();
    },
  });
  const usesParams = /\$[a-z]/.test(sqlText);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate();
  };
  const cols = preview?.columns.map((c) => c.name) ?? [];
  return (
    <form className="form card-inset" onSubmit={submit} data-testid="widget-form">
      <div className="row-wrap">
        <label className="field">
          <span>Title</span>
          <input value={d.title} onChange={(e) => set("title", e.target.value)} maxLength={128} required data-testid="widget-title" />
        </label>
        <label className="field">
          <span>Source</span>
          <select value={d.source} onChange={(e) => set("source", e.target.value as Draft["source"])} data-testid="widget-source">
            <option value="sql">SQL</option>
            <option value="saved">Saved query</option>
            <option value="metric">Metric</option>
          </select>
        </label>
        {d.source !== "metric" && (
          <label className="field">
            <span>Engine</span>
            <select value={d.engine} onChange={(e) => set("engine", e.target.value as Draft["engine"])} data-testid="widget-engine">
              <option value="duckdb">DuckDB</option>
              <option value="trino">Trino (full profile)</option>
            </select>
          </label>
        )}
      </div>
      {d.source === "metric" && (
        <div className="row-wrap">
          <label className="field">
            <span>Metric</span>
            <select
              value={d.metric}
              onChange={(e) => setMetric({ metric: e.target.value, by: "", grain: "", since: "", until: "" })}
              required
              data-testid="widget-metric"
            >
              <option value="">Choose…</option>
              {(metrics.data ?? []).map((m) => (
                <option key={m.name}>{m.name}</option>
              ))}
            </select>
          </label>
          {metric && splitsOf(metric).length > 0 && (
            <label className="field">
              <span>Split by</span>
              <select value={d.by} onChange={(e) => setMetric({ by: e.target.value })} data-testid="widget-metric-by">
                <option value="">Nothing</option>
                {splitsOf(metric).map((x) => (
                  <option key={x}>{x}</option>
                ))}
              </select>
            </label>
          )}
          {metric?.time_column && (
            <>
              <label className="field">
                <span>Over time</span>
                <select value={d.grain} onChange={(e) => setMetric({ grain: e.target.value as Draft["grain"] })} data-testid="widget-metric-grain">
                  <option value="">Total</option>
                  {GRAINS.map((g) => (
                    <option key={g} value={g}>
                      By {g}
                    </option>
                  ))}
                </select>
              </label>
              {(["since", "until"] as const).map((k) => (
                <label key={k} className="field" title="A date like 2026-01-31, or a dashboard parameter like $start_date">
                  <span>{k === "since" ? "From" : "Before"}</span>
                  <input value={d[k]} onChange={(e) => set(k, e.target.value)} placeholder="date or $parameter" data-testid={`widget-metric-${k}`} />
                </label>
              ))}
            </>
          )}
        </div>
      )}
      {d.source === "sql" && (
        <label className="field">
          <span>
            SQL <span className="muted small">(one SELECT; dashboard parameters as $name)</span>
          </span>
          <textarea
            className="mono"
            rows={5}
            value={d.sql}
            onChange={(e) => set("sql", e.target.value)}
            placeholder="SELECT trade_date, symbol, close FROM lakehouse.gld_markets.fct_daily_features WHERE symbol = $symbol"
            required
            data-testid="widget-sql"
          />
        </label>
      )}
      {d.source === "saved" && (
        <label className="field">
          <span>Saved query</span>
          <select value={d.savedId} onChange={(e) => set("savedId", e.target.value)} required data-testid="widget-saved-query">
            <option value="">Choose…</option>
            {(saved.data ?? []).map((s) => (
              <option key={String(s.id)} value={String(s.id)}>
                {s.name}
              </option>
            ))}
          </select>
        </label>
      )}
      {d.source !== "metric" && (
        <div className="row-wrap">
          <button type="button" className="btn btn-sm" disabled={!sqlText || run.isPending || usesParams} onClick={() => run.mutate()} data-testid="widget-preview">
            <Icon name="play" /> {run.isPending ? "Running…" : "Preview columns"}
          </button>
          {usesParams && <span className="muted small">Preview is unavailable for SQL with parameters; type the field names.</span>}
          {run.isError && (
            <span className="err small" role="alert">
              {errorMessage(run.error)}
            </span>
          )}
          {preview && <span className="muted small">Columns: {cols.join(", ")}</span>}
        </div>
      )}
      <div className="row-wrap">
        <label className="field">
          <span>Chart</span>
          <select value={d.type} onChange={(e) => set("type", e.target.value as ChartType)} data-testid="widget-type">
            {CHART_TYPES.map((t) => (
              <option key={t.id} value={t.id}>
                {t.label}
              </option>
            ))}
          </select>
        </label>
        {d.type === "map" && (
          <label className="field">
            <span>Map of</span>
            <select value={d.places} onChange={(e) => set("places", e.target.value as Places)} data-testid="widget-places">
              <option value="countries">Countries</option>
              <option value="us_states">States of the USA</option>
              <option value="us_counties">Counties of the USA</option>
              <option value="points">Points (latitude and longitude)</option>
            </select>
          </label>
        )}
        {d.type !== "table" && d.type !== "kpi" && (
          <label className="field">
            <span>{d.type === "map" ? PLACE_LABEL[d.places] : "X"}</span>
            <input value={d.x} onChange={(e) => set("x", e.target.value)} list="widget-cols" data-testid="widget-x" />
          </label>
        )}
        {d.type !== "table" && (
          <label className="field">
            <span>{d.type === "kpi" || d.type === "map" ? "Value" : "Y (comma-separated)"}</span>
            <input value={d.y} onChange={(e) => set("y", e.target.value)} list="widget-cols" data-testid="widget-y" />
          </label>
        )}
        {d.type === "map" && d.places !== "points" && (
          <label className="field">
            <span>Two colours meet at</span>
            <input type="number" step="any" value={d.middle ?? ""} placeholder="0" onChange={(e) => set("middle", e.target.value)} data-testid="widget-middle" />
          </label>
        )}
        {!["table", "kpi", "map"].includes(d.type) && (
          <label className="field">
            <span>Series / colour</span>
            <input value={d.series} onChange={(e) => set("series", e.target.value)} list="widget-cols" data-testid="widget-series" />
          </label>
        )}
        {d.type !== "table" && (
          <label className="field">
            <span>Aggregation</span>
            <select value={d.aggregation} onChange={(e) => set("aggregation", e.target.value as ChartAggregation)} data-testid="widget-aggregation">
              {AGGREGATIONS.map((a) => (
                <option key={a} value={a}>
                  {a}
                </option>
              ))}
            </select>
          </label>
        )}
        <label className="field">
          <span>Width</span>
          <select value={d.w} onChange={(e) => set("w", Number(e.target.value))} data-testid="widget-width">
            {[3, 4, 6, 8, 12].map((w) => (
              <option key={w} value={w}>
                {w}/12
              </option>
            ))}
          </select>
        </label>
        <datalist id="widget-cols">
          {cols.map((c) => (
            <option key={c} value={c} />
          ))}
        </datalist>
      </div>
      {save.isError && (
        <div className="err small mono-wrap" role="alert" data-testid="widget-error">
          {errorMessage(save.error)}
        </div>
      )}
      <div className="form-actions">
        <button type="button" className="btn" onClick={onDone}>
          Cancel
        </button>
        <button type="submit" className="btn btn-primary" disabled={!d.title.trim() || !(d.source === "metric" ? d.metric : sqlText) || save.isPending} data-testid="widget-save">
          <Icon name="save" /> {save.isPending ? "Saving…" : "Add widget"}
        </button>
      </div>
    </form>
  );
}

// ------------------------------------------------------------------ widget card

function WidgetCard({
  w,
  result,
  editing,
  onDelete,
}: {
  w: DashboardWidget;
  result: WidgetResult | undefined;
  editing: boolean;
  onDelete: () => void;
}) {
  const [asTable, setAsTable] = useState(false);
  const p = w.position;
  return (
    <section
      className={`dash-widget dash-${w.chart.type}`}
      style={{ gridColumn: `${p.x + 1} / span ${p.w}`, gridRow: `${p.y + 1} / span ${p.h}` }}
      data-testid="dashboard-widget"
      data-widget-title={w.title}
      data-status={result?.status ?? "empty"}
    >
      <header className="dash-widget-head">
        <h3 title={w.saved_query_name ? `Saved query: ${w.saved_query_name}` : w.metric ? `Metric: ${w.metric.name}` : undefined}>{w.title}</h3>
        <span className="row-wrap">
          {result && result.status !== "ok" && <StatusChip status={result.status === "rejected" ? "denied" : "failed"} />}
          {w.chart.type !== "table" && w.chart.type !== "kpi" && result?.status === "ok" && (
            <button
              type="button"
              className="btn btn-ghost btn-sm"
              onClick={() => setAsTable((t) => !t)}
              aria-pressed={asTable}
              title={asTable ? "Show chart" : "Show as table"}
              data-testid="widget-toggle-table"
            >
              <Icon name={asTable ? "chart" : "table"} size={14} />
            </button>
          )}
          {editing && (
            <button type="button" className="btn btn-ghost btn-sm" aria-label={`Remove widget ${w.title}`} onClick={onDelete} data-testid="widget-delete">
              <Icon name="trash" size={14} />
            </button>
          )}
        </span>
      </header>
      <div className="dash-widget-body">
        {!result ? (
          <p className="muted small">Not refreshed yet.</p>
        ) : result.status !== "ok" ? (
          <div className="err small mono-wrap" role="alert" data-testid="widget-result-error">
            {result.error}
          </div>
        ) : (
          <WidgetChart spec={w.chart} columns={result.columns} rows={result.rows} asTable={asTable} />
        )}
      </div>
      {result?.truncated && <p className="muted small">Truncated to {result.row_count} rows.</p>}
    </section>
  );
}

// ------------------------------------------------------------------ dashboard view

function DashboardView({ id }: { id: string }) {
  const user = useUser();
  const canRefresh = hasRole(user, "analyst");
  const qc = useQueryClient();
  const navigate = useNavigate();
  const q = useQuery({ queryKey: ["dashboard", id], queryFn: () => api.dashboard(id) });
  const [params, setParams] = useState<Record<string, unknown> | null>(null);
  const [editing, setEditing] = useState(false);
  const [adding, setAdding] = useState(false);
  const [results, setResults] = useState<DashboardResults | null>(null);

  useEffect(() => {
    if (q.data && params === null) setParams(initialParams(q.data.parameters));
  }, [q.data, params]);

  const cached = useQuery({
    queryKey: ["dashboard-results", id, params],
    queryFn: () => api.dashboardResults(id, params ?? {}),
    enabled: params !== null,
  });
  useEffect(() => {
    if (cached.data) setResults(cached.data);
  }, [cached.data]);

  const refresh = useMutation({
    mutationFn: (force: boolean) => api.refreshDashboard(id, params ?? {}, force),
    onSuccess: (r) => {
      setResults(r);
      qc.setQueryData(["dashboard-results", id, params], r);
      void qc.invalidateQueries({ queryKey: ["dashboards"] });
    },
  });
  // Widgets without a result (a first visit, other values, a widget just added): analysts and above compute them once.
  const missing = cached.isSuccess && results ? (q.data?.widgets ?? []).filter((w) => !(w.id in results.results)).map((w) => w.id).join() : "";
  const asked = useRef("");
  useEffect(() => {
    const ask = `${missing} ${JSON.stringify(params)}`;
    if (!missing || !canRefresh || refresh.isPending || asked.current === ask) return;
    asked.current = ask;
    refresh.mutate(false);
  }, [missing, canRefresh, refresh.isPending, params]); // eslint-disable-line react-hooks/exhaustive-deps

  const removeWidget = useMutation({
    mutationFn: (wid: string) => api.deleteWidget(id, wid),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["dashboard", id] }),
  });
  const remove = useMutation({
    mutationFn: () => api.deleteDashboard(id),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["dashboards"] });
      navigate("/dashboards");
    },
  });

  return (
    <QueryView q={q} lines={8}>
      {(d) => {
        const refreshedAt = results?.last_refreshed_at ?? d.last_refreshed_at;
        return (
          <div className="page">
            <PageHeader
              title={
                <span className="title-row">
                  <Link to="/dashboards" className="muted small">
                    Dashboards
                  </Link>
                  <span aria-hidden="true" className="muted">
                    /
                  </span>
                  <span data-testid="dashboard-title">{d.name}</span>
                </span>
              }
              subtitle={d.description || `${d.widgets.length} widgets · by ${d.created_by}${d.project ? ` · project ${d.project}` : ""}`}
              actions={
                <span className="row-wrap">
                  <span className="muted small" data-testid="dashboard-refreshed-at" title={refreshedAt ? fmtDate(refreshedAt) : undefined}>
                    {refreshedAt ? `Refreshed ${fmtRelative(refreshedAt)}` : "Never refreshed"}
                  </span>
                  {canRefresh && (
                    <button
                      type="button"
                      className="btn btn-primary"
                      onClick={() => refresh.mutate(true)}
                      disabled={refresh.isPending || params === null}
                      data-testid="dashboard-refresh"
                      title="Run every widget now with your role"
                    >
                      <Icon name="refresh" /> {refresh.isPending ? "Refreshing…" : "Refresh"}
                    </button>
                  )}
                  {d.can_edit && (
                    <button type="button" className="btn" aria-pressed={editing} onClick={() => setEditing((e) => !e)} data-testid="dashboard-edit">
                      <Icon name="edit" /> {editing ? "Done" : "Edit"}
                    </button>
                  )}
                </span>
              }
            />
            {params && (
              <ParamControls
                defs={d.parameters}
                values={params}
                onChange={(v) => {
                  setParams(v);
                  refresh.reset();
                }}
              />
            )}
            {!canRefresh && <p className="muted small">You see the results of the last refresh. Refreshing runs SQL and needs the analyst role.</p>}
            {refresh.isError && (
              <div className="err small" role="alert" data-testid="dashboard-refresh-error">
                {errorMessage(refresh.error)}
              </div>
            )}
            {d.last_refresh_error && <p className="warn small">{d.last_refresh_error}</p>}
            {editing && (
              <Card
                title="Edit dashboard"
                actions={
                  <span className="row-wrap">
                    <button type="button" className="btn btn-sm" onClick={() => setAdding(true)} disabled={adding} data-testid="widget-add">
                      <Icon name="plus" /> Add widget
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm btn-danger"
                      onClick={() => window.confirm(`Delete dashboard “${d.name}”?`) && remove.mutate()}
                      data-testid="dashboard-delete"
                    >
                      <Icon name="trash" /> Delete dashboard
                    </button>
                  </span>
                }
              >
                {adding ? (
                  <WidgetEditor dashboard={d} onDone={() => setAdding(false)} />
                ) : (
                  <p className="muted small">
                    Widgets run one read-only SELECT each, with the role of whoever refreshes. Parameters: {d.parameters.map((p) => `$${p.name}`).join(", ") || "none"}.
                  </p>
                )}
              </Card>
            )}
            {editing && (
              <History
                queryKey={["dashboard", id, "versions"]}
                load={() => api.dashboardVersions(id)}
                restore={(v) => api.restoreDashboard(id, v)}
                onRestored={() => {
                  void qc.invalidateQueries({ queryKey: ["dashboard-results", id] });
                  void qc.invalidateQueries({ queryKey: ["dashboard", id] });
                  void qc.invalidateQueries({ queryKey: ["dashboards"] });
                }}
                note="Going back brings back the widgets, parameters and refresh schedule of that version. You can undo it here too."
              />
            )}
            {d.widgets.length === 0 ? (
              <EmptyState title="No widgets yet">{d.can_edit ? "Use Edit → Add widget to chart a saved query or SQL." : "The owner has not added widgets."}</EmptyState>
            ) : (
              <div className="dash-grid" data-testid="dashboard-grid">
                {d.widgets.map((w) => (
                  <WidgetCard
                    key={w.id}
                    w={w}
                    result={results?.results[w.id]}
                    editing={editing}
                    onDelete={() => window.confirm(`Remove widget “${w.title}”?`) && removeWidget.mutate(w.id)}
                  />
                ))}
              </div>
            )}
          </div>
        );
      }}
    </QueryView>
  );
}

// ------------------------------------------------------------------ list

function DashboardList() {
  const user = useUser();
  const canCreate = hasRole(user, "analyst");
  const qc = useQueryClient();
  const navigate = useNavigate();
  const list = useQuery({ queryKey: ["dashboards"], queryFn: () => api.dashboards() });
  const templates = useQuery({ queryKey: ["dashboard-templates"], queryFn: api.dashboardTemplates, staleTime: 300_000 });
  const [name, setName] = useState("");
  const create = useMutation({
    mutationFn: () => api.createDashboard({ name: name.trim() }),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["dashboards"] });
      navigate(`/dashboards/${d.id}`);
    },
  });
  const fromTemplate = useMutation({
    mutationFn: (t: string) => api.createDashboardFromTemplate(t),
    onSuccess: (d) => {
      void qc.invalidateQueries({ queryKey: ["dashboards"] });
      navigate(`/dashboards/${d.id}`);
    },
  });
  const err = create.error ?? fromTemplate.error;
  return (
    <div className="page">
      <PageHeader title="Dashboards" subtitle="Charts over SQL and saved queries. Results are computed with the role of whoever refreshes." />
      {canCreate && (
        <Card title="New dashboard">
          <form
            className="row-wrap"
            onSubmit={(e) => {
              e.preventDefault();
              if (name.trim()) create.mutate();
            }}
          >
            <label className="field field-inline">
              <span className="sr-only">Dashboard name</span>
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Dashboard name" maxLength={128} data-testid="dashboard-name" />
            </label>
            <button type="submit" className="btn btn-primary" disabled={!name.trim() || create.isPending} data-testid="dashboard-create">
              <Icon name="plus" /> Create
            </button>
            {(templates.data ?? []).map((t) => (
              <button
                key={t.name}
                type="button"
                className="btn"
                title={t.description}
                disabled={fromTemplate.isPending}
                onClick={() => fromTemplate.mutate(t.name)}
                data-testid={`dashboard-template-${t.name}`}
              >
                <Icon name="chart" /> From template: {t.title}
              </button>
            ))}
          </form>
          {err && (
            <div className="err small" role="alert" data-testid="dashboard-create-error">
              {errorMessage(err)}
            </div>
          )}
        </Card>
      )}
      <Card title="All dashboards">
        <QueryView q={list}>
          {(rows: DashboardSummary[]) =>
            rows.length === 0 ? (
              <EmptyState title="No dashboards yet">{canCreate ? "Create one above or start from the Weather overview template." : "Analysts and engineers create dashboards."}</EmptyState>
            ) : (
              <div className="table-scroll">
                <table className="list" data-testid="dashboards-table">
                  <thead>
                    <tr>
                      <th scope="col">Dashboard</th>
                      <th scope="col">Widgets</th>
                      <th scope="col">Owner</th>
                      <th scope="col">Last refreshed</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rows.map((d) => (
                      <tr key={d.id} data-testid="dashboard-row" data-dashboard-name={d.name}>
                        <td>
                          <Link to={`/dashboards/${d.id}`} data-testid="dashboard-link">
                            <strong>{d.name}</strong>
                          </Link>
                          {d.description && <div className="muted small clamp-1">{d.description}</div>}
                        </td>
                        <td className="tabular">{d.widget_count}</td>
                        <td>{d.created_by}</td>
                        <td className="small" title={d.last_refreshed_at ? fmtDate(d.last_refreshed_at) : undefined}>
                          {d.last_refreshed_at ? fmtRelative(d.last_refreshed_at) : "—"}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )
          }
        </QueryView>
      </Card>
      {canCreate && (
        <Deleted
          queryKey={["dashboards", "deleted"]}
          load={api.deletedDashboards}
          restore={(a) => api.restoreDashboard(a.id!, a.version_id)}
          onRestored={(a) => {
            void qc.invalidateQueries({ queryKey: ["dashboards"] });
            navigate(`/dashboards/${a.id}`);
          }}
        />
      )}
    </div>
  );
}

export default function DashboardsPage() {
  const { dashboardId } = useParams();
  const view = useMemo(() => (dashboardId ? <DashboardView key={dashboardId} id={dashboardId} /> : <DashboardList />), [dashboardId]);
  return view;
}
