// Which groups made a metric change from one period to another (ADR-0104).
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../api/endpoints";
import type { Metric, MetricChangeQuery, MetricChangeResult, MetricGrain } from "../api/types";
import { GRAINS } from "../lib/metrics";
import { Card, QueryView } from "./ui";

const num = (v: number | null) => (v === null ? "–" : v.toLocaleString(undefined, { maximumFractionDigits: 2 }));
const signed = (v: number | null) => (v !== null && v > 0 ? `+${num(v)}` : num(v));
const pct = (v: number | null) => (v === null ? "" : ` (${signed(v)}%)`);

/** "2026-02-01 to 2026-02-28", from the first day and the day after the last. */
export function dates(span: { since: string; until: string }): string {
  const last = new Date(`${span.until}T00:00:00Z`);
  last.setUTCDate(last.getUTCDate() - 1);
  const end = last.toISOString().slice(0, 10);
  return end === span.since ? end : `${span.since} to ${end}`;
}

function Result({ r }: { r: MetricChangeResult }) {
  const unit = r.unit ? ` ${r.unit}` : "";
  return (
    <div className="stack" data-testid="metric-why-result">
      <p>
        <strong>
          {signed(r.change)}
          {unit}
          {pct(r.change_pct)}
        </strong>
        : {num(r.after.value)}
        {unit} from {dates(r.after)}, and {num(r.before.value)}
        {unit} from {dates(r.before)}.
      </p>
      {r.dimensions.length === 0 && <p className="muted small">It has no dimension that tells more.</p>}
      {r.dimensions.map((d) => {
        const largest = Math.max(...d.rows.map((g) => Math.abs(g.change ?? 0)), 0) || 1;
        return (
          <div key={d.by} className="table-wrap">
            <table className="list" data-testid={`metric-why-${d.by}`}>
              <thead>
                <tr>
                  <th>{d.by}</th>
                  <th className="num">Before</th>
                  <th className="num">After</th>
                  <th className="num">Change</th>
                  <th aria-hidden="true" style={{ width: "30%" }} />
                </tr>
              </thead>
              <tbody>
                {d.rows.map((g) => (
                  <tr key={JSON.stringify(g.value)}>
                    <td>{g.value === null ? <span className="muted">none</span> : String(g.value)}</td>
                    <td className="num">{num(g.before)}</td>
                    <td className="num">{num(g.after)}</td>
                    <td className="num">
                      {signed(g.change)}
                      {pct(g.change_pct)}
                    </td>
                    <td aria-hidden="true">
                      <div className={`change-bar${(g.change ?? 0) < 0 ? " down" : ""}`} style={{ width: `${(Math.abs(g.change ?? 0) / largest) * 100}%` }} />
                    </td>
                  </tr>
                ))}
                {d.others !== undefined && (
                  <tr className="muted">
                    <td>{d.groups - d.rows.length} others</td>
                    <td />
                    <td />
                    <td className="num">{signed(d.others)}</td>
                    <td />
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        );
      })}
      {!r.adds_up && r.dimensions.length > 0 && (
        <p className="muted small">This metric is not a sum, so the changes of the groups do not add up to the whole change.</p>
      )}
    </div>
  );
}

export function MetricWhy({ metric }: { metric: Metric }) {
  const [period, setPeriod] = useState<MetricGrain>("month");
  const [compare, setCompare] = useState<"before" | "year_before">("before");
  const [asked, setAsked] = useState<MetricChangeQuery | null>(null);
  const q = useQuery({
    queryKey: ["metric-why", metric.name, metric.updated_at, asked],
    queryFn: () => api.explainMetric(metric.name, asked ?? {}),
    enabled: asked !== null,
    retry: false,
  });
  return (
    <Card title="What changed" testId="metric-why">
      <div className="stack">
        <div className="row-wrap">
          <label className="field">
            <span>The last complete</span>
            <select value={period} onChange={(e) => setPeriod(e.target.value as MetricGrain)} data-testid="metric-why-period">
              {GRAINS.map((g) => (
                <option key={g}>{g}</option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>Compared with</span>
            <select value={compare} onChange={(e) => setCompare(e.target.value as "before" | "year_before")} data-testid="metric-why-compare">
              <option value="before">the {period} before</option>
              <option value="year_before">the same {period} a year earlier</option>
            </select>
          </label>
          <button type="button" className="btn btn-sm" disabled={q.isFetching} onClick={() => setAsked({ period, compare })} data-testid="metric-why-ask">
            Find what made the difference
          </button>
        </div>
        {asked && <QueryView q={q}>{(r) => <Result r={r} />}</QueryView>}
      </div>
    </Card>
  );
}
