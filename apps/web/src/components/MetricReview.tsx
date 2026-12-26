// How all metrics did in the last complete period, next to their own history (ADR-0108).
import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Link } from "react-router";
import { api } from "../api/endpoints";
import type { MetricReviewPeriod, MetricReviewResult } from "../api/types";
import { GoalProgress } from "./MetricGoal";
import { dates } from "./MetricWhy";
import { Card, QueryView } from "./ui";

const PERIODS: MetricReviewPeriod[] = ["day", "week", "month", "quarter"];
const num = (v?: number | null) => (v === null || v === undefined ? "–" : v.toLocaleString(undefined, { maximumFractionDigits: 2 }));

function Result({ r }: { r: MetricReviewResult }) {
  const odd = r.metrics.filter((m) => m.unusual).length;
  return (
    <div className="stack" data-testid="metric-review-result">
      <p>
        <strong>{odd === 0 ? "Nothing unusual" : `${odd} unusual`}</strong> in the last complete {r.period} ({dates(r)}).
      </p>
      <div className="table-wrap">
        <table className="list">
          <thead>
            <tr>
              <th>Metric</th>
              <th className="num">Value</th>
              <th className="num">{r.period === "day" ? "A week before" : `The ${r.period} before`}</th>
              <th className="num">Change</th>
              <th className="num">Usually</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {r.metrics.map((m) => (
              <tr key={m.metric}>
                <td>
                  <Link to={`/metrics?metric=${encodeURIComponent(m.metric)}`}>{m.metric}</Link>
                </td>
                {m.error ? (
                  <td colSpan={5} className="muted">
                    Could not be read: {m.error}
                  </td>
                ) : (
                  <>
                    <td className="num">
                      {num(m.value)} {m.unit}
                    </td>
                    <td className="num">{num(m.before)}</td>
                    <td className="num">{m.change_pct === null || m.change_pct === undefined ? "–" : `${m.change_pct > 0 ? "+" : ""}${num(m.change_pct)}%`}</td>
                    <td className="num">{m.usual ? `${num(m.usual.low)} to ${num(m.usual.high)}` : <span className="muted">too little history</span>}</td>
                    <td>{m.unusual && <span className="badge badge-warn">unusual</span>}</td>
                  </>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {(r.goals ?? []).map((g) => (
        <GoalProgress key={g.metric} g={g} named />
      ))}
      {r.left_out > 0 && <p className="muted small">{r.left_out} more metrics were left out.</p>}
      {r.without_time.length > 0 && <p className="muted small">Without a time column: {r.without_time.join(", ")}.</p>}
    </div>
  );
}

export function MetricReview() {
  const [period, setPeriod] = useState<MetricReviewPeriod>("week");
  const [asked, setAsked] = useState<MetricReviewPeriod | null>(null);
  const q = useQuery({
    queryKey: ["metric-review", asked],
    queryFn: () => api.reviewMetrics(asked ?? "week"),
    enabled: asked !== null,
    retry: false,
  });
  return (
    <Card title="How the numbers are doing" testId="metric-review">
      <div className="stack">
        <div className="row-wrap" style={{ alignItems: "flex-end" }}>
          <label className="field">
            <span>The last complete</span>
            <select value={period} onChange={(e) => setPeriod(e.target.value as MetricReviewPeriod)} data-testid="metric-review-period">
              {PERIODS.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </label>
          <button type="button" className="btn btn-sm" disabled={q.isFetching} onClick={() => setAsked(period)} data-testid="metric-review-ask">
            Review all metrics
          </button>
        </div>
        {asked && <QueryView q={q}>{(r) => <Result r={r} />}</QueryView>}
      </div>
    </Card>
  );
}
