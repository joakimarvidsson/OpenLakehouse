import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useSearchParams } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Metric, MetricGrain, MetricIn, MetricQuery, MetricResult } from "../api/types";
import { WidgetChart } from "../components/Chart";
import { Deleted, History } from "../components/History";
import { MetricAlerts } from "../components/MetricAlerts";
import { MetricLookups } from "../components/MetricLookups";
import { MetricForecast } from "../components/MetricForecast";
import { GoalField, MetricGoalCard } from "../components/MetricGoal";
import { MetricReview } from "../components/MetricReview";
import { MetricWhy } from "../components/MetricWhy";
import { Icon } from "../components/Icon";
import { Card, EmptyState, KeyValues, PageHeader, QueryView } from "../components/ui";
import { hasRole, useUser } from "../lib/auth";
import { fmtCell } from "../lib/format";
import { chartOf, GRAINS, splitsOf } from "../lib/metrics";

const EMPTY: MetricIn = { name: "", description: "", table: "", expression: "", filter: "", time_column: null, dimensions: [], unit: "" };

export function MetricForm({
  metric,
  table = "",
  onSaved,
  onCancel,
}: {
  metric?: Metric;
  table?: string;
  onSaved: (m: Metric) => void;
  onCancel: () => void;
}) {
  const [m, setM] = useState<MetricIn>(metric ?? { ...EMPTY, table });
  const schema = useQuery({ queryKey: ["sql-schema", "prod"], queryFn: () => api.sqlSchema() });
  const set = (change: Partial<MetricIn>) => setM((old) => ({ ...old, ...change }));
  const tables = schema.data?.tables ?? [];
  const columnsOf = (name: string) => tables.find((t) => `${t.namespace}.${t.table}` === name.trim().toLowerCase())?.columns ?? [];
  const columns = columnsOf(m.table);
  const times = columns.filter((c) => /^(date|timestamp)/i.test(c.type)).map((c) => c.name);
  if (m.time_column && !times.includes(m.time_column)) times.push(m.time_column);
  // A column that is gone stays listed, so that it can be unticked.
  const splits = [...new Set([...columns.map((c) => c.name), ...m.dimensions])];
  const suggest = useMutation({ mutationFn: () => api.suggestMetrics(m.table.trim().toLowerCase()) });
  const save = useMutation({
    mutationFn: () => {
      const { name, description, table, expression, filter, time_column, dimensions, lookups = [], unit, goal = null } = m;
      const body = { name: name.trim(), description, table: table.trim(), expression, filter, time_column, dimensions, lookups, unit, goal: time_column ? goal : null };
      return metric ? api.updateMetric(body) : api.createMetric(body);
    },
    onSuccess: onSaved,
  });
  return (
    <form
      className="form"
      autoComplete="off"
      data-testid="metric-form"
      onSubmit={(e: FormEvent) => {
        e.preventDefault();
        save.mutate();
      }}
    >
      <div className="row-wrap">
        <label className="field">
          <span>Name</span>
          <input value={m.name} disabled={!!metric} onChange={(e) => set({ name: e.target.value })} placeholder="revenue" data-testid="metric-name" />
        </label>
        <label className="field field-grow">
          <span>Table</span>
          <input
            value={m.table}
            list="metric-tables"
            onChange={(e) => set({ table: e.target.value, time_column: null, dimensions: [], lookups: [] })}
            placeholder="gld_sales.orders"
            data-testid="metric-table"
          />
          <datalist id="metric-tables">
            {tables.map((t) => (
              <option key={`${t.namespace}.${t.table}`} value={`${t.namespace}.${t.table}`} />
            ))}
          </datalist>
        </label>
        <label className="field">
          <span>Unit</span>
          <input value={m.unit} onChange={(e) => set({ unit: e.target.value })} placeholder="EUR" data-testid="metric-unit" />
        </label>
      </div>
      {!metric && (
        <div className="stack">
          <div className="row-wrap">
            <button
              type="button"
              className="btn btn-sm"
              disabled={suggest.isPending || columns.length === 0}
              onClick={() => suggest.mutate()}
              title="Drafts metrics from the table's columns and their descriptions. No table rows are sent."
              data-testid="metric-suggest"
            >
              <Icon name="chat" /> {suggest.isPending ? "Drafting metrics…" : "Suggest metrics"}
            </button>
            {suggest.isError && (
              <span className="err small" role="alert">
                {errorMessage(suggest.error)}
              </span>
            )}
            {suggest.data?.metrics.length === 0 && <span className="muted small">No new metrics suggested by {suggest.data.model}.</span>}
          </div>
          {suggest.data && suggest.data.metrics.length > 0 && (
            <ul className="query-list" data-testid="metric-suggestions">
              {suggest.data.metrics.map((s) => (
                <li key={s.name}>
                  <span>
                    <strong>{s.name}</strong> {s.description}
                  </span>
                  <span className="query-meta">
                    <code>
                      {s.expression}
                      {s.filter && ` where ${s.filter}`}
                    </code>
                    <button type="button" className="btn btn-sm" onClick={() => setM(s)} aria-label={`Use ${s.name}`}>
                      Use
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
      <label className="field">
        <span>What it means, in the words people use for it</span>
        <input
          value={m.description}
          onChange={(e) => set({ description: e.target.value })}
          placeholder="Paid orders without tax, also called sales"
          data-testid="metric-description"
        />
      </label>
      <label className="field">
        <span>Calculation, as an SQL aggregate</span>
        <input
          className="mono"
          value={m.expression}
          onChange={(e) => set({ expression: e.target.value })}
          placeholder="sum(amount)"
          spellCheck={false}
          data-testid="metric-expression"
        />
      </label>
      <label className="field">
        <span>Only rows where (optional)</span>
        <input
          className="mono"
          value={m.filter}
          onChange={(e) => set({ filter: e.target.value })}
          placeholder="status = 'paid'"
          spellCheck={false}
          data-testid="metric-filter"
        />
      </label>
      <label className="field">
        <span>Time column</span>
        <select value={m.time_column ?? ""} onChange={(e) => set({ time_column: e.target.value || null })} data-testid="metric-time">
          <option value="">None</option>
          {times.map((t) => (
            <option key={t}>{t}</option>
          ))}
        </select>
      </label>
      <fieldset className="field" data-testid="metric-dimensions">
        <legend className="small">Can be split and filtered by</legend>
        {splits.length === 0 && <p className="muted small">Choose a table to see its columns.</p>}
        <div className="row-wrap">
          {splits.map((c) => (
            <label key={c} className="small">
              <input
                type="checkbox"
                checked={m.dimensions.includes(c)}
                onChange={(e) => set({ dimensions: e.target.checked ? [...m.dimensions, c] : m.dimensions.filter((d) => d !== c) })}
              />{" "}
              {c}
            </label>
          ))}
        </div>
      </fieldset>
      <MetricLookups value={m.lookups ?? []} own={columns} columnsOf={columnsOf} onChange={(lookups) => set({ lookups })} />
      {m.time_column && <GoalField value={m.goal ?? null} onChange={(goal) => set({ goal })} />}
      {save.isError && (
        <div className="err" role="alert" data-testid="metric-error">
          {errorMessage(save.error)}
        </div>
      )}
      <div className="row-wrap">
        <button
          type="submit"
          className="btn btn-primary"
          disabled={!m.name.trim() || !m.table.trim() || !m.expression.trim() || save.isPending}
          data-testid="metric-save"
        >
          <Icon name="save" /> {metric ? "Save changes" : "Create metric"}
        </button>
        <button type="button" className="btn" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function Values({ r, grain, by }: { r: MetricResult; grain: string; by: string }) {
  const [asTable, setAsTable] = useState(false);
  if (!grain && !by) {
    return (
      <div className="kpi" data-testid="metric-value">
        <span className="kpi-value tabular">{fmtCell(r.rows[0]?.[0] ?? null)}</span>
        <span className="kpi-label muted small">{r.unit || r.metric}</span>
      </div>
    );
  }
  if (r.rows.length === 0) return <EmptyState title="No rows">No rows match this period.</EmptyState>;
  return (
    <div className="stack">
      <div className="row-wrap">
        <button type="button" className="btn btn-sm" onClick={() => setAsTable(!asTable)} data-testid="metric-as-table">
          {asTable ? "Show chart" : "Show table"}
        </button>
        {r.unit && <span className="muted small">in {r.unit}</span>}
        {r.truncated && <span className="muted small">Only the first {r.rows.length} rows</span>}
      </div>
      <WidgetChart spec={chartOf(r.metric, grain, by)} columns={r.columns} rows={r.rows} asTable={asTable} />
    </div>
  );
}

/** A widget with what is on the screen. It follows the definition when that changes. */
function AddToDashboard({ metric, query }: { metric: string; query: MetricQuery & { by: string[] } }) {
  const qc = useQueryClient();
  const [board, setBoard] = useState("");
  const boards = useQuery({ queryKey: ["dashboards"], queryFn: () => api.dashboards() });
  const mine = (boards.data ?? []).filter((d) => d.can_edit);
  const by = query.by[0] ?? "";
  const add = useMutation({
    mutationFn: async () => {
      const now = await api.dashboard(board);
      const y = Math.max(0, ...now.widgets.map((w) => w.position.y + w.position.h));
      const chart = chartOf(metric, query.grain ?? "", by);
      const kpi = chart.type === "kpi";
      const title = [metric, by && `by ${by}`, query.grain && `per ${query.grain}`].filter(Boolean).join(" ");
      return api.addWidget(board, { title, metric: { name: metric, ...query }, chart, position: { x: 0, y, w: kpi ? 3 : 6, h: kpi ? 2 : 4 } });
    },
    onSuccess: (d) => {
      qc.setQueryData(["dashboard", d.id], d);
      void qc.invalidateQueries({ queryKey: ["metrics"] });
    },
  });
  if (mine.length === 0) return null;
  return (
    <div className="row-wrap">
      <label className="field field-inline">
        <span>Add this to</span>
        <select
          value={board}
          onChange={(e) => {
            setBoard(e.target.value);
            add.reset();
          }}
          data-testid="metric-board"
        >
          <option value="">Choose a dashboard…</option>
          {mine.map((d) => (
            <option key={d.id} value={d.id}>
              {d.name}
            </option>
          ))}
        </select>
      </label>
      <button type="button" className="btn btn-sm" disabled={!board || add.isPending} onClick={() => add.mutate()} data-testid="metric-add">
        <Icon name="plus" /> Add
      </button>
      {add.isSuccess && (
        <span className="small" role="status">
          Added. <Link to={`/dashboards/${encodeURIComponent(add.data.id)}`}>Open {add.data.name}</Link>
        </span>
      )}
      {add.isError && (
        <span className="err small" role="alert">
          {errorMessage(add.error)}
        </span>
      )}
    </div>
  );
}

export function MetricExplorer({ metric }: { metric: Metric }) {
  const [grain, setGrain] = useState<MetricGrain | "">("");
  const [by, setBy] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const query = { by: by ? [by] : [], grain: grain || null, since: since || null, until: until || null };
  // The definition is part of the key: a changed metric has other values.
  const q = useQuery({
    queryKey: ["metric-values", metric.name, metric.updated_at, grain, by, since, until],
    queryFn: () => api.queryMetric(metric.name, query),
  });
  return (
    <Card title="Values">
      <div className="stack">
        <div className="row-wrap">
          {metric.time_column && (
            <>
              <label className="field">
                <span>Over time</span>
                <select value={grain} onChange={(e) => setGrain(e.target.value as MetricGrain | "")} data-testid="metric-grain">
                  <option value="">Total</option>
                  {GRAINS.map((g) => (
                    <option key={g} value={g}>
                      By {g}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field">
                <span>From</span>
                <input type="date" value={since} onChange={(e) => setSince(e.target.value)} data-testid="metric-since" />
              </label>
              <label className="field">
                <span>Before</span>
                <input type="date" value={until} onChange={(e) => setUntil(e.target.value)} data-testid="metric-until" />
              </label>
            </>
          )}
          {splitsOf(metric).length > 0 && (
            <label className="field">
              <span>Split by</span>
              <select value={by} onChange={(e) => setBy(e.target.value)} data-testid="metric-by">
                <option value="">Nothing</option>
                {splitsOf(metric).map((d) => (
                  <option key={d}>{d}</option>
                ))}
              </select>
            </label>
          )}
        </div>
        <QueryView q={q}>
          {(r) => (
            <>
              <Values r={r} grain={grain} by={by} />
              <details>
                <summary className="small">The SQL that gave this</summary>
                <pre className="mono small" data-testid="metric-sql">
                  {r.sql}
                </pre>
                <Link className="btn btn-sm" to={`/sql?sql=${encodeURIComponent(r.sql)}`}>
                  Open in the SQL Editor
                </Link>
              </details>
              <AddToDashboard key={JSON.stringify(query)} metric={metric.name} query={query} />
            </>
          )}
        </QueryView>
      </div>
    </Card>
  );
}

function Definition({ metric, onGone }: { metric: Metric; onGone: () => void }) {
  const user = useUser();
  const qc = useQueryClient();
  const canEdit = hasRole(user, "engineer");
  const [editing, setEditing] = useState(false);
  const refresh = () => qc.invalidateQueries({ predicate: (q) => /^(deleted-)?metric/.test(String(q.queryKey[0])) });
  const remove = useMutation({
    mutationFn: () => api.deleteMetric(metric.name),
    onSuccess: () => {
      onGone();
      void refresh();
    },
  });
  const [ns = "", table = ""] = metric.table.split(".");
  return (
    <>
      <Card
        title={metric.name}
        testId="metric-definition"
        actions={
          canEdit &&
          !editing && (
            <>
              <button type="button" className="btn btn-sm" onClick={() => setEditing(true)} data-testid="metric-edit">
                <Icon name="edit" /> Edit
              </button>
              <button type="button" className="btn btn-sm" disabled={remove.isPending} onClick={() => remove.mutate()} data-testid="metric-delete">
                <Icon name="trash" /> Delete
              </button>
            </>
          )
        }
      >
        {editing ? (
          <MetricForm
            metric={metric}
            onCancel={() => setEditing(false)}
            onSaved={() => {
              setEditing(false);
              void refresh();
            }}
          />
        ) : (
          <div className="stack">
            {metric.description && <p>{metric.description}</p>}
            <KeyValues
              items={[
                ["Calculation", <code key="e">{metric.expression}</code>],
                ...(metric.filter ? [["Only rows where", <code key="f">{metric.filter}</code>] as [string, React.ReactNode]] : []),
                [
                  "Table",
                  <Link key="t" to={`/data/${encodeURIComponent(ns)}/${encodeURIComponent(table)}`}>
                    {metric.table}
                  </Link>,
                ],
                ["Time column", metric.time_column ?? "None"],
                ["Split by", splitsOf(metric).join(", ") || "Nothing"],
                ...(metric.lookups ?? []).map((x): [string, React.ReactNode] => [`From ${x.table}`, `${x.columns.join(", ")} (by ${x.on})`]),
                ...(metric.dashboards.length
                  ? [
                      [
                        "On dashboards",
                        <span key="d" className="row-wrap" data-testid="metric-dashboards">
                          {metric.dashboards.map((d) => (
                            <Link key={d.id} to={`/dashboards/${encodeURIComponent(d.id)}`}>
                              {d.name}
                            </Link>
                          ))}
                        </span>,
                      ] as [string, React.ReactNode],
                    ]
                  : []),
              ]}
            />
            {remove.isError && (
              <div className="err small" role="alert">
                {errorMessage(remove.error)}
              </div>
            )}
          </div>
        )}
      </Card>
      {hasRole(user, "analyst") && metric.goal && <MetricGoalCard metric={metric} />}
      {hasRole(user, "analyst") && <MetricExplorer metric={metric} />}
      {hasRole(user, "analyst") && metric.time_column && <MetricWhy key={`why-${metric.updated_at}`} metric={metric} />}
      {hasRole(user, "analyst") && metric.time_column && <MetricForecast key={`next-${metric.updated_at}`} metric={metric} />}
      {hasRole(user, "analyst") && <MetricAlerts metric={metric} />}
      {canEdit && (
        <History
          queryKey={["metric-versions", metric.name]}
          load={() => api.metricVersions(metric.name)}
          restore={(v) => api.restoreMetric(metric.name, v)}
          onRestored={() => void refresh()}
          note="Going back changes the definition for everyone who uses this metric. You can undo it here too."
        />
      )}
    </>
  );
}

export default function MetricsPage() {
  const user = useUser();
  const qc = useQueryClient();
  const [params, setParams] = useSearchParams();
  // A table's page links here with ?table= to define a metric on it.
  const forTable = params.get("table") ?? "";
  const [creating, setCreating] = useState(forTable !== "" && hasRole(user, "engineer"));
  const q = useQuery({ queryKey: ["metrics"], queryFn: api.metrics });
  const canEdit = hasRole(user, "engineer");
  const open = (name: string | null) => {
    setCreating(false);
    setParams(name ? { metric: name } : {});
  };
  const refresh = () => qc.invalidateQueries({ predicate: (x) => /^(deleted-)?metric/.test(String(x.queryKey[0])) });
  return (
    <div className="stack" data-testid="metrics-page">
      <PageHeader
        title="Metrics"
        subtitle="Define a number once. People, the assistant and connected apps then ask for it by name and get the same answer."
        actions={
          canEdit && (
            <button type="button" className="btn btn-primary" onClick={() => setCreating(true)} data-testid="metric-new">
              <Icon name="plus" /> New metric
            </button>
          )
        }
      />
      {creating && (
        <Card title="New metric">
          <MetricForm
            table={forTable}
            onCancel={() => open(null)}
            onSaved={(m) => {
              void refresh();
              open(m.name);
            }}
          />
        </Card>
      )}
      <QueryView q={q}>
        {(metrics) => {
          const current = metrics.find((m) => m.name === params.get("metric"));
          return (
            <>
              {metrics.length === 0 ? (
                !creating && (
                  <EmptyState title="No metrics yet">
                    {canEdit ? "Start with a number that people ask for often, such as revenue." : "An engineer can define the first one."}
                  </EmptyState>
                )
              ) : (
                <Card title="All metrics">
                  <ul className="query-list" data-testid="metric-list">
                    {metrics.map((m) => (
                      <li key={m.name}>
                        <Link to={`/metrics?metric=${encodeURIComponent(m.name)}`} aria-current={m === current ? "true" : undefined}>
                          {m.name}
                        </Link>
                        <span className="query-meta">
                          <span className="muted">{m.description || m.table}</span>
                        </span>
                      </li>
                    ))}
                  </ul>
                </Card>
              )}
              {!current && !creating && hasRole(user, "analyst") && metrics.some((m) => m.time_column) && <MetricReview />}
              {params.get("metric") && !current && !q.isFetching && (
                <div className="err small" role="alert">
                  There is no metric {params.get("metric")}.
                </div>
              )}
              {current && <Definition key={current.name} metric={current} onGone={() => open(null)} />}
            </>
          );
        }}
      </QueryView>
      {canEdit && (
        <Deleted
          queryKey={["deleted-metrics"]}
          load={api.deletedMetrics}
          restore={(a) => api.restoreMetric(a.name, a.version_id)}
          onRestored={(a) => {
            void refresh();
            open(a.name);
          }}
        />
      )}
    </div>
  );
}
