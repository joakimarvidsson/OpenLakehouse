// What comes next in the rows of a query, from their own past (ADR-0165).
import { useMutation } from "@tanstack/react-query";
import { useMemo } from "react";
import { api } from "../api/endpoints";
import type { Cell, ChartSpec, SeriesForecastResult } from "../api/types";
import { WidgetChart } from "./Chart";
import { ErrorState } from "./ui";

const ENOUGH = 10;
const MOST = 10_000;
const COLUMNS = [
  { name: "date", type: "DATE" },
  { name: "past", type: "DOUBLE" },
  { name: "forecast", type: "DOUBLE" },
  { name: "low", type: "DOUBLE" },
  { name: "high", type: "DOUBLE" },
];
const SPEC: ChartSpec = { type: "line", x: "date", y: ["past", "forecast", "low", "high"], aggregation: "none" };
const RANGE = ["low", "high"];
const num = (v: number) => v.toLocaleString(undefined, { maximumFractionDigits: Math.abs(v) < 10 ? 3 : 1 });

/** A date and a number in each row, and enough of them. The server says what else is wrong. */
export function canForecast(columns: { name: string; type: string }[], rows: Cell[][]): boolean {
  const date = columns.findIndex((c) => /^(date|timestamp)/i.test(c.type) || /^(year|quarter)$/i.test(c.name));
  return (
    date >= 0 &&
    rows.length >= ENOUGH &&
    rows.length <= MOST &&
    columns.some((c, i) => i !== date && /int|double|float|real|decimal/i.test(c.type))
  );
}

/** The last part of the past, about five times as long as the forecast, and the forecast after it. */
export function seriesRows(r: SeriesForecastResult): Cell[][] {
  const past = r.history.slice(-Math.max(r.forecast.length * 5, 24));
  return [
    ...past.map(([day, v], i): Cell[] => (i === past.length - 1 ? [day, v, v, v, v] : [day, v, null, null, null])),
    ...r.forecast.map((f): Cell[] => [f.date, null, f.value, f.low, f.high]),
  ];
}

export function SeriesForecast({ columns, rows }: { columns: { name: string; type: string }[]; rows: Cell[][] }) {
  const ask = useMutation({
    mutationFn: () =>
      api.forecastRows(
        columns.map((c) => c.name),
        rows,
      ),
  });
  const r = ask.data;
  const chart = useMemo(() => (r ? seriesRows(r) : []), [r]);
  return (
    <div className="stack series-forecast" data-testid="series-forecast">
      <div className="row">
        <button type="button" className="btn" onClick={() => (r ? ask.reset() : ask.mutate())} disabled={ask.isPending} data-testid="series-forecast-run">
          {ask.isPending ? "Working it out…" : r ? "Hide what comes next" : "What comes next?"}
        </button>
      </div>
      {ask.error && <ErrorState error={ask.error} title="No forecast" />}
      {r && (
        <div className="stack" data-testid="series-forecast-result">
          <WidgetChart spec={SPEC} columns={COLUMNS} rows={chart} quiet={RANGE} />
          <div className="table-wrap">
            <table className="list">
              <thead>
                <tr>
                  <th>When</th>
                  <th className="num">{r.value}</th>
                  <th className="num">Range</th>
                </tr>
              </thead>
              <tbody>
                {r.forecast.map((f) => (
                  <tr key={f.date}>
                    <td>{f.when}</td>
                    <td className="num">{num(f.value)}</td>
                    <td className="num">
                      {num(f.low)} to {num(f.high)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="muted small">
            Method: {r.method}, the closest of a few that were tried on the recent past
            {r.off_by_pct !== null && `. It was off by ${num(r.off_by_pct)}% there`}. It knows only the past, not what is planned.
            {r.maybe_incomplete && ` ${r.maybe_incomplete} is not over yet: if the values are sums, leave it out of the query.`}
          </p>
        </div>
      )}
    </div>
  );
}
