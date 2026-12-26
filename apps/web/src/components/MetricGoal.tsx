// A goal for each period on a metric, and whether the current one will reach it (ADR-0111).
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { Metric, MetricGoal as Goal, MetricGoalProgress } from "../api/types";
import { dates } from "./MetricWhy";
import { Card, QueryView } from "./ui";

const num = (v: number | null) => (v === null ? "–" : v.toLocaleString(undefined, { maximumFractionDigits: 2 }));
const PERIODS: Goal["period"][] = ["week", "month", "quarter", "year"];
const STATUS: Record<MetricGoalProgress["status"], [string, string]> = {
  reached: ["reached", "chip-ok"],
  on_track: ["on track", "chip-ok"],
  close: ["could go either way", "chip-warn"],
  behind: ["behind", "chip-err"],
  missed: ["missed", "chip-err"],
  unknown: ["too early to say", "chip-muted"],
};

export function describeGoal(g: Goal, unit: string): string {
  return `${g.direction === "at_least" ? "At least" : "At most"} ${num(g.value)}${unit ? ` ${unit}` : ""} each ${g.period}`;
}

export function GoalProgress({ g, named }: { g: MetricGoalProgress; named?: boolean }) {
  const [label, tone] = STATUS[g.status];
  const unit = g.unit ? ` ${g.unit}` : "";
  const size = Math.max(g.goal, g.expected ?? 0, g.so_far ?? 0) || 1;
  const part = (v: number | null) => `${Math.min(Math.max((v ?? 0) / size, 0), 1) * 100}%`;
  return (
    <div className="stack" data-testid={`goal-${g.metric}`}>
      <p>
        {named && <Link to={`/metrics?metric=${encodeURIComponent(g.metric)}`}>{g.metric}</Link>} {describeGoal({ ...g, value: g.goal }, g.unit)}{" "}
        <span className={`chip ${tone}`}>{label}</span>
      </p>
      <div className="goal-bar" aria-hidden="true">
        <div className="goal-expected" style={{ width: part(g.expected) }} />
        <div className="goal-so-far" style={{ width: part(g.so_far) }} />
        <div className="goal-mark" style={{ left: part(g.goal) }} />
      </div>
      <p className="muted small">
        {dates(g)}: {num(g.so_far)}
        {unit} so far{g.data_until && `, with data until ${g.data_until}`}.
        {g.expected !== null && ` Expected at the end: ${num(g.expected)}${unit}`}
        {g.expected !== null && (g.low !== null && g.high !== null && g.low !== g.high ? ` (${num(g.low)} to ${num(g.high)}).` : ".")}
      </p>
    </div>
  );
}

export function MetricGoalCard({ metric }: { metric: Metric }) {
  const q = useQuery({ queryKey: ["metric-goal", metric.name, metric.updated_at], queryFn: () => api.metricGoal(metric.name), retry: false });
  return (
    <Card title="Goal" testId="metric-goal">
      <QueryView q={q}>{(g) => <GoalProgress g={g} />}</QueryView>
    </Card>
  );
}

/** The part of the metric form that sets the goal. */
export function GoalField({ value, onChange }: { value: Goal | null; onChange: (g: Goal | null) => void }) {
  return (
    <fieldset className="field">
      <legend>Goal (optional)</legend>
      <div className="row-wrap">
        <select
          value={value?.period ?? ""}
          onChange={(e) => onChange(e.target.value ? { direction: "at_least", value: 0, ...value, period: e.target.value as Goal["period"] } : null)}
          aria-label="Goal period"
          data-testid="metric-goal-period"
        >
          <option value="">No goal</option>
          {PERIODS.map((p) => (
            <option key={p} value={p}>
              Each {p}
            </option>
          ))}
        </select>
        {value && (
          <>
            <select
              value={value.direction}
              onChange={(e) => onChange({ ...value, direction: e.target.value as Goal["direction"] })}
              aria-label="Goal direction"
              data-testid="metric-goal-direction"
            >
              <option value="at_least">at least</option>
              <option value="at_most">at most</option>
            </select>
            <input
              type="number"
              step="any"
              value={Number.isNaN(value.value) ? "" : value.value}
              onChange={(e) => onChange({ ...value, value: e.target.valueAsNumber })}
              required
              aria-label="Goal value"
              data-testid="metric-goal-value"
            />
          </>
        )}
      </div>
    </fieldset>
  );
}
