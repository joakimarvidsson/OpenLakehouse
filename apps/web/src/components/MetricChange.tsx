import type { MetricIn, MetricLookup } from "../api/types";
import { describeGoal } from "./MetricGoal";

const LABELS: [keyof MetricIn, string][] = [
  ["description", "Meaning"],
  ["table", "Table"],
  ["expression", "Calculation"],
  ["filter", "Only rows where"],
  ["time_column", "Time column"],
  ["dimensions", "Split by"],
  ["lookups", "Split by, from other tables"],
  ["unit", "Unit"],
  ["goal", "Goal"],
];

const lookup = (x: MetricLookup) => `${x.columns.join(", ")} from ${x.table} (${x.on} = ${x.key || x.on})`;
const text = (v: MetricIn[keyof MetricIn]) =>
  (Array.isArray(v) ? v.map((x) => (typeof x === "string" ? x : lookup(x))).join(", ") : v && typeof v === "object" ? describeGoal(v, "") : (v ?? "")) || "nothing";

/** A new metric, or what a change does to one and where it shows (ADR-0096). */
export function MetricChange({ p }: { p: { metric: MetricIn; before: MetricIn | null; dashboards: string[] } }) {
  const { metric, before } = p;
  const shown = LABELS.filter(([k]) => (before ? text(before[k]) !== text(metric[k]) : text(metric[k]) !== "nothing"));
  return (
    <>
      <ul className="muted small" data-testid="metric-change">
        {shown.map(([k, label]) => (
          <li key={k}>
            {label}: {before && <><del>{text(before[k])}</del> → </>}
            <code>{text(metric[k])}</code>
          </li>
        ))}
      </ul>
      {p.dashboards.length > 0 && <p className="small">Changes what these dashboards show: {p.dashboards.join(", ")}</p>}
    </>
  );
}
