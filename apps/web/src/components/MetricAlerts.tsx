import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { errorMessage } from "../api/client";
import { api } from "../api/endpoints";
import type { Metric, MetricAlert, MetricAlertIn, MetricGrain, MetricUsual } from "../api/types";
import { fmtRelative } from "../lib/format";
import { GRAINS } from "../lib/metrics";
import { browserTimezone, toCron, when } from "./ScheduledQuestions";
import { Card } from "./ui";

const num = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 2 });

/** "revenue of the last month is below 30 EUR" */
export function describeAlert(a: Pick<MetricAlert, "metric" | "measure" | "period" | "op" | "threshold" | "filters" | "unit">): string {
  const only = a.filters.map((f) => ` where ${f.column} ${f.op} ${Array.isArray(f.value) ? f.value.join(", ") : String(f.value)}`).join(" and");
  const period = a.period ? ` of the last ${a.period}` : "";
  const unit = a.unit ? ` ${a.unit}` : "";
  if (a.measure === "unusual") return `${a.metric}${period}${only} is unusual`;
  const moved =
    a.op === "below" && a.threshold < 0
      ? `fell by more than ${num(-a.threshold)}%`
      : a.op === "above" && a.threshold >= 0
        ? `rose by more than ${num(a.threshold)}%`
        : `changed by ${a.op === "above" ? "more" : "less"} than ${num(a.threshold)}%`;
  return a.measure === "value"
    ? `${a.metric}${period}${only} is ${a.op} ${num(a.threshold)}${unit}`
    : `${a.metric}${period}${only} ${moved} from the ${a.period} before`;
}

export const describeUsual = (u?: MetricUsual | null) => (u ? `, usually ${num(u.low)} to ${num(u.high)}` : "");

/** What the last check found. */
export function describeResult(a: MetricAlert): string {
  if (a.state === "error") return `Could not check: ${a.error}`;
  if (a.state === null) return "Not checked yet";
  const value = a.value === null ? "" : `${num(a.value)}${a.unit ? ` ${a.unit}` : ""}`;
  if (a.state === "no_data" && a.measure === "unusual" && value) return `Now ${value}, with too little history to say what is usual`;
  if (a.state === "no_data") return value ? `Now ${value}, with nothing to compare it with` : "No data for this period";
  const change = a.measure === "change_pct" && a.compared !== null ? ` (${a.compared > 0 ? "+" : ""}${num(a.compared)}%)` : "";
  return `Now ${value}${change}${describeUsual(a.usual)}`;
}

const signed = (v: number) => (v > 0 ? `+${num(v)}` : num(v));

/** "Since the month before: SE -60 (-60%), NO +5", by the dimension that tells the most. */
export function describeWhy(a: MetricAlert): string {
  if (a.state !== "alert" || !a.why) return "";
  const groups = a.why.rows.map(
    (g) => `${g.value === null ? "none" : String(g.value)} ${signed(g.change ?? 0)}${g.change_pct === null ? "" : ` (${signed(g.change_pct)}%)`}`,
  );
  return `Since the ${a.period} before, by ${a.why.by}: ${groups.join(", ")}`;
}

const why = (a: MetricAlert) =>
  `The metric ${a.metric} reached a limit I set: ${describeAlert(a)}. ${describeResult(a)}. Which dimensions explain it?`;

/** The user's metrics that reached their limit or could not be checked. Hidden when there are none. */
export function HomeAlerts() {
  const q = useQuery({ queryKey: ["metric-alerts"], queryFn: api.metricAlerts, refetchInterval: 60_000, retry: false });
  const now = (Array.isArray(q.data) ? q.data : []).filter((a) => a.enabled && (a.state === "alert" || a.state === "error"));
  if (now.length === 0) return null;
  return (
    <Card title="Metric alerts" testId="home-metric-alerts">
      <ul className="query-list">
        {now.slice(0, 5).map((a) => (
          <li key={a.id} data-testid="home-alert">
            <Link to={`/metrics?metric=${encodeURIComponent(a.metric)}`}>{describeAlert(a)}</Link>
            <p className="small">{describeResult(a)}</p>
            {a.why && <p className="muted small">{describeWhy(a)}</p>}
            <span className="query-meta">
              <span className="muted">since {fmtRelative(a.state_since)}</span>
              {a.state === "alert" && <Link to={`/assistant?q=${encodeURIComponent(why(a))}`}>Ask the assistant why</Link>}
            </span>
          </li>
        ))}
        {now.length > 5 && <li className="muted">and {now.length - 5} more</li>}
      </ul>
    </Card>
  );
}

/** The user's limits on one metric, with a form for a new one. */
export function MetricAlerts({ metric }: { metric: Metric }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["metric-alerts"], queryFn: api.metricAlerts, retry: false });
  const refresh = () => qc.invalidateQueries({ queryKey: ["metric-alerts"] });
  const [measure, setMeasure] = useState<MetricAlertIn["measure"]>("value");
  const [period, setPeriod] = useState<MetricGrain | "">("");
  const [op, setOp] = useState<MetricAlertIn["op"]>("below");
  const [limit, setLimit] = useState("");
  const [time, setTime] = useState("07:00");
  const create = useMutation({
    mutationFn: () =>
      api.createMetricAlert({
        metric: metric.name,
        measure,
        period: period || null,
        op: measure === "unusual" ? "above" : op,
        threshold: measure === "unusual" ? 3 : Number(limit),
        cron: toCron(time, "day"),
        timezone: browserTimezone(),
      }),
    onSuccess: () => {
      setLimit("");
      void refresh();
    },
  });
  const check = useMutation({ mutationFn: api.checkMetricAlert, onSuccess: refresh });
  const toggle = useMutation({ mutationFn: (a: MetricAlert) => api.setMetricAlert(a.id, !a.enabled), onSuccess: refresh });
  const remove = useMutation({ mutationFn: api.deleteMetricAlert, onSuccess: refresh });
  const outside = useQuery({ queryKey: ["notify-alert-targets"], queryFn: api.notifyAlertTargets, retry: false });
  const places = Array.isArray(outside.data) ? outside.data : [];
  const tell = useMutation({ mutationFn: (a: MetricAlert) => api.tellMetricAlert(a.id, !a.tell), onSuccess: refresh });
  const busy = tell.isPending || check.isPending || toggle.isPending || remove.isPending;
  const failed = create.error ?? check.error ?? toggle.error ?? tell.error ?? remove.error;
  const mine = (Array.isArray(q.data) ? q.data : []).filter((a) => a.metric === metric.name);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    create.mutate();
  };
  return (
    <Card title="Your alerts" testId="metric-alerts">
      <div className="stack">
        <p className="muted small">Checked every day, and shown on your home page and in the menu. Only you see them{places.length > 0 && ", unless you send them on"}.
        </p>
        {mine.length > 0 && (
          <ul className="query-list">
            {mine.map((a) => (
              <li key={a.id} data-testid="metric-alert" data-state={a.state ?? ""}>
                <span>
                  {a.enabled && a.state === "alert" && <strong>Alert: </strong>}
                  {describeAlert(a)}
                  {a.state === "alert" && a.why && <span className="muted small"> {describeWhy(a)}</span>}
                </span>
                <span className="query-meta">
                  <span className="muted">
                    {describeResult(a)}
                    {a.checked_at && `, checked ${fmtRelative(a.checked_at)}`}. {a.enabled ? when(a) : "Paused"}
                  </span>
                  {(places.length > 0 || a.tell) && (
                    <label className="row-wrap small" title="The message names the metric and links to it, without its value">
                      <input type="checkbox" checked={!!a.tell} disabled={busy} onChange={() => tell.mutate(a)} />
                      {places.length > 0 ? `Also tell ${places.join(", ")}` : "Also tell outside (no destination is set up)"}
                    </label>
                  )}
                  <button type="button" className="btn btn-sm" disabled={busy} onClick={() => check.mutate(a.id)}>
                    Check now
                  </button>
                  <button type="button" className="btn btn-sm" disabled={busy} onClick={() => toggle.mutate(a)}>
                    {a.enabled ? "Pause" : "Resume"}
                  </button>
                  <button type="button" className="btn btn-sm" disabled={busy} onClick={() => remove.mutate(a.id)} aria-label={`Delete alert ${describeAlert(a)}`}>
                    Delete
                  </button>
                </span>
              </li>
            ))}
          </ul>
        )}
        {measure === "unusual" && (
          <p className="muted small">Compares with the metric’s own history: a day with the same day of the 8 weeks before, a week or month with the 12 before.</p>
        )}
        <form className="row-wrap" style={{ alignItems: "flex-end" }} onSubmit={submit} data-testid="metric-alert-form">
          {metric.time_column && (
            <>
              <label className="field">
                <span>Tell me when</span>
                <select
                  value={measure}
                  onChange={(e) => {
                    const next = e.target.value as MetricAlertIn["measure"];
                    setMeasure(next);
                    if (next !== "value" && !period) setPeriod("week");
                    if (next === "unusual" && period === "year") setPeriod("month");
                  }}
                  data-testid="metric-alert-measure"
                >
                  <option value="value">The value</option>
                  <option value="change_pct">The change in %</option>
                  <option value="unusual">Something unusual</option>
                </select>
              </label>
              <label className="field" title="Only complete ones: yesterday, last week, last month">
                <span>Of</span>
                <select value={period} onChange={(e) => setPeriod(e.target.value as MetricGrain | "")} data-testid="metric-alert-period">
                  {measure === "value" && <option value="">All data</option>}
                  {GRAINS.filter((g) => measure !== "unusual" || g !== "year").map((g) => (
                    <option key={g} value={g}>
                      The last {g}
                    </option>
                  ))}
                </select>
              </label>
            </>
          )}
          {measure !== "unusual" && (
            <>
              <label className="field">
                <span>Is</span>
                <select value={op} onChange={(e) => setOp(e.target.value as MetricAlertIn["op"])} data-testid="metric-alert-op">
                  <option value="below">Below</option>
                  <option value="above">Above</option>
                </select>
              </label>
              <label className="field">
                <span>Limit{measure === "change_pct" ? " (%)" : metric.unit ? ` (${metric.unit})` : ""}</span>
                <input
                  type="number"
                  step="any"
                  value={limit}
                  onChange={(e) => setLimit(e.target.value)}
                  placeholder={measure === "change_pct" ? "-10" : ""}
                  required
                  data-testid="metric-alert-limit"
                />
              </label>
            </>
          )}
          <label className="field">
            <span>Checked at ({browserTimezone()})</span>
            <input type="time" value={time} onChange={(e) => setTime(e.target.value)} required data-testid="metric-alert-time" />
          </label>
          <button type="submit" className="btn" disabled={(limit === "" && measure !== "unusual") || !time || create.isPending} data-testid="metric-alert-create">
            {create.isPending ? "Checking" : "Add alert"}
          </button>
        </form>
        {failed && (
          <div className="err small" role="alert">
            {errorMessage(failed)}
          </div>
        )}
      </div>
    </Card>
  );
}
