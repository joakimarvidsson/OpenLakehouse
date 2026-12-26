// What a metric will probably be next, from its own past (ADR-0109).
import { useQuery } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { api } from "../api/endpoints";
import type { Cell, ChartSpec, Metric, MetricForecastResult, MetricReviewPeriod } from "../api/types";
import { WidgetChart } from "./Chart";
import { dates } from "./MetricWhy";
import { Card, QueryView } from "./ui";

const PERIODS: MetricReviewPeriod[] = ["day", "week", "month", "quarter"];
const num = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: 2 });

const COLUMNS = [
  { name: "from", type: "DATE" },
  { name: "past", type: "DOUBLE" },
  { name: "forecast", type: "DOUBLE" },
  { name: "low", type: "DOUBLE" },
  { name: "high", type: "DOUBLE" },
];
const SPEC: ChartSpec = { type: "line", x: "from", y: ["past", "forecast", "low", "high"], aggregation: "none" };

const RANGE = ["low", "high"];

/** The last part of the past, about four times as long as the forecast, and the forecast after it. */
export function forecastRows(r: MetricForecastResult): Cell[][] {
  const past = r.history.slice(-Math.max(r.forecast.length * 4, 12));
  return [
    ...past.map(([day, v], i): Cell[] => (i === past.length - 1 ? [day, v, v, v, v] : [day, v, null, null, null])),
    ...r.forecast.map((f): Cell[] => [f.since, null, f.value, f.low, f.high]),
  ];
}

function Result({ r }: { r: MetricForecastResult }) {
  const rows = useMemo(() => forecastRows(r), [r]);
  const unit = r.unit ? ` ${r.unit}` : "";
  return (
    <div className="stack" data-testid="metric-forecast-result">
      <WidgetChart spec={SPEC} columns={COLUMNS} rows={rows} quiet={RANGE} />
      <div className="table-wrap">
        <table className="list">
          <thead>
            <tr>
              <th>When</th>
              <th className="num">Forecast</th>
              <th className="num">Range</th>
            </tr>
          </thead>
          <tbody>
            {r.forecast.map((f) => (
              <tr key={f.since}>
                <td>
                  {dates(f)} {f.current && <span className="muted">(now, all of it)</span>}
                </td>
                <td className="num">
                  {num(f.value)}
                  {unit}
                </td>
                <td className="num">
                  {num(f.low)} to {num(f.high)}
                </td>
              </tr>
            ))}
          </tbody>
          {r.total !== null && r.forecast.length > 1 && (
            <tfoot>
              <tr>
                <td>Together</td>
                <td className="num">
                  {num(r.total)}
                  {unit}
                </td>
                <td />
              </tr>
            </tfoot>
          )}
        </table>
      </div>
      <p className="muted small">
        Method: {r.method}, the closest of a few that were tried on the recent past
        {r.off_by_pct !== null && `. It was off by ${num(r.off_by_pct)}% there`}. The range held about 9 of 10 values. It knows only the past, not what is
        planned.
        {r.late && ` The newest data is from ${r.history[r.history.length - 1]?.[0]}, and the forecast starts after it.`}
      </p>
    </div>
  );
}

export function MetricForecast({ metric }: { metric: Metric }) {
  const [period, setPeriod] = useState<MetricReviewPeriod>("month");
  const [asked, setAsked] = useState<MetricReviewPeriod | null>(null);
  const q = useQuery({
    queryKey: ["metric-forecast", metric.name, metric.updated_at, asked],
    queryFn: () => api.forecastMetric(metric.name, asked ?? "month"),
    enabled: asked !== null,
    retry: false,
  });
  return (
    <Card title="What comes next" testId="metric-forecast">
      <div className="stack">
        <div className="row-wrap" style={{ alignItems: "flex-end" }}>
          <label className="field">
            <span>Per</span>
            <select value={period} onChange={(e) => setPeriod(e.target.value as MetricReviewPeriod)} data-testid="metric-forecast-period">
              {PERIODS.map((p) => (
                <option key={p}>{p}</option>
              ))}
            </select>
          </label>
          <button type="button" className="btn btn-sm" disabled={q.isFetching} onClick={() => setAsked(period)} data-testid="metric-forecast-ask">
            Forecast
          </button>
        </div>
        {asked && <QueryView q={q}>{(r) => <Result r={r} />}</QueryView>}
      </div>
    </Card>
  );
}
