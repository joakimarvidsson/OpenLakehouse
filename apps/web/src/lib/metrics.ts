import type { ChartSpec, MetricGrain, MetricIn } from "../api/types";

export const GRAINS: MetricGrain[] = ["day", "week", "month", "quarter", "year"];

/** One number, lines over time, or bars for a split without time. */
export function chartOf(metric: string, grain: string, by: string): ChartSpec {
  if (!grain && !by) return { type: "kpi", x: null, y: [metric], series: null, aggregation: "none" };
  return { type: grain ? "line" : "bar", x: grain || by, y: [metric], series: grain && by ? by : null, aggregation: "none" };
}

/** Everything a metric can be split by, also the columns of other tables (ADR-0103). */
export const splitsOf = (m: MetricIn): string[] => [...m.dimensions, ...(m.lookups ?? []).flatMap((x) => x.columns)];
