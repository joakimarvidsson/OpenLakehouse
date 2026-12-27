// Pure chart-data helpers for dashboard widgets (ADR-0020). No ECharts import here, so vitest can test them.
import type { Cell, ChartAggregation, ChartSpec } from "../api/types";

/** Categorical slots in fixed order (validated: dataviz reference palette; light vs #ffffff, dark vs #151e26). */
export const SERIES_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"];
export const SERIES_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#008300", "#9085e9", "#e66767"];
/** Never cycle hues: series beyond the palette are not drawn (the widget says so and the table shows all rows). */
export const MAX_SERIES = SERIES_LIGHT.length;

export interface Column {
  name: string;
  type: string;
}

export interface ChartSeries {
  name: string;
  data: (number | null)[];
}

export interface CategoryData {
  categories: string[];
  series: ChartSeries[];
  hiddenSeries: number;
}

export interface ScatterData {
  series: { name: string; data: [number, number][]; names: string[] }[];
  hiddenSeries: number;
}

export function toNumber(v: Cell | undefined): number | null {
  if (v === null || v === undefined || typeof v === "object") return null;
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (typeof v === "boolean") return v ? 1 : 0;
  const n = Number(v);
  return v.trim() !== "" && Number.isFinite(n) ? n : null;
}

export function label(v: Cell | undefined): string {
  if (v === null || v === undefined) return "∅";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

export function aggregate(values: (number | null)[], agg: ChartAggregation): number | null {
  if (agg === "count") return values.length;
  const nums = values.filter((v): v is number => v !== null);
  if (nums.length === 0) return null;
  switch (agg) {
    case "sum":
      return nums.reduce((a, b) => a + b, 0);
    case "avg":
      return nums.reduce((a, b) => a + b, 0) / nums.length;
    case "min":
      return Math.min(...nums);
    case "max":
      return Math.max(...nums);
    default:
      return nums[nums.length - 1]!; // "none": the last value for a repeated x
  }
}

export function colIndex(columns: Column[], name: string | null | undefined): number {
  if (!name) return -1;
  return columns.findIndex((c) => c.name === name);
}

/** Missing fields named by a spec (e.g. after the SQL changed) — the widget shows an error instead of a chart. */
export function missingFields(spec: ChartSpec, columns: Column[]): string[] {
  const wanted = [spec.x, ...spec.y, spec.series].filter((f): f is string => Boolean(f));
  if (spec.type === "table") return [];
  return wanted.filter((f) => colIndex(columns, f) < 0);
}

/** bar / line / area: x as categories (first-seen order, i.e. the SQL's ORDER BY), one series per
 *  (series value × y field), values aggregated per x. */
export function categoryData(spec: ChartSpec, columns: Column[], rows: Cell[][]): CategoryData {
  const xi = colIndex(columns, spec.x);
  const si = colIndex(columns, spec.series);
  const ys = spec.y.map((y) => ({ name: y, i: colIndex(columns, y) }));
  const categories: string[] = [];
  const catPos = new Map<string, number>();
  const buckets = new Map<string, Map<number, (number | null)[]>>();
  const order: string[] = [];
  for (const r of rows) {
    const x = label(r[xi]);
    if (!catPos.has(x)) {
      catPos.set(x, categories.length);
      categories.push(x);
    }
    const pos = catPos.get(x)!;
    for (const y of ys) {
      const key = si >= 0 ? (ys.length > 1 ? `${label(r[si])} · ${y.name}` : label(r[si])) : y.name;
      if (!buckets.has(key)) {
        buckets.set(key, new Map());
        order.push(key);
      }
      const b = buckets.get(key)!;
      if (!b.has(pos)) b.set(pos, []);
      b.get(pos)!.push(toNumber(r[y.i]));
    }
  }
  const agg = spec.aggregation ?? "none";
  const series = order.slice(0, MAX_SERIES).map((name) => {
    const b = buckets.get(name)!;
    return { name, data: categories.map((_, i) => (b.has(i) ? aggregate(b.get(i)!, agg) : null)) };
  });
  return { categories, series, hiddenSeries: Math.max(0, order.length - MAX_SERIES) };
}

/** Points, each with the first text of its row that is not shown otherwise, such as a country, so that a reader can tell which one it is. */
export function scatterData(spec: ChartSpec, columns: Column[], rows: Cell[][]): ScatterData {
  const xi = colIndex(columns, spec.x);
  const si = colIndex(columns, spec.series);
  const yi = colIndex(columns, spec.y[0]);
  const ti = columns.findIndex((c, i) => /^(VARCHAR|string|text)/i.test(c.type) && ![xi, yi, si].includes(i));
  const groups = new Map<string, { data: [number, number][]; names: string[] }>();
  for (const r of rows) {
    const x = toNumber(r[xi]);
    const y = toNumber(r[yi]);
    if (x === null || y === null) continue;
    const key = si >= 0 ? label(r[si]) : spec.y[0]!;
    if (!groups.has(key)) groups.set(key, { data: [], names: [] });
    groups.get(key)!.data.push([x, y]);
    groups.get(key)!.names.push(ti >= 0 ? label(r[ti]) : "");
  }
  const all = [...groups.entries()];
  return {
    series: all.slice(0, MAX_SERIES).map(([name, points]) => ({ name, ...points })),
    hiddenSeries: Math.max(0, all.length - MAX_SERIES),
  };
}

/** The headline number of a KPI widget: the aggregation of the first y field over all rows ("none": first row). */
export function kpiValue(spec: ChartSpec, columns: Column[], rows: Cell[][]): number | string | null {
  const i = colIndex(columns, spec.y[0]);
  if (i < 0 || rows.length === 0) return null;
  const agg = spec.aggregation ?? "none";
  if (agg === "none") {
    const v = rows[0]![i];
    if (v === null || v === undefined) return null;
    // A year is a name and not an amount: 2024, not 2,024. Neither is text that the query wrote.
    const asWritten = /^(var)?char|^text|^string/i.test(columns[i]!.type) || /(^|_)year$/i.test(columns[i]!.name);
    return asWritten ? label(v) : (toNumber(v) ?? label(v));
  }
  return aggregate(
    rows.map((r) => toNumber(r[i])),
    agg,
  );
}

const NUMERIC = /^(tiny|small|big|u)?int|integer|long|short|double|float|real|decimal|numeric|hugeint/i;

export function isNumericType(t: string): boolean {
  return NUMERIC.test(t);
}

/** A starting chart for a result: first non-numeric column as x, numeric columns as y. */
export function suggestChart(columns: Column[]): Pick<ChartSpec, "x" | "y" | "series"> {
  const nums = columns.filter((c) => isNumericType(c.type)).map((c) => c.name);
  const dims = columns.filter((c) => !isNumericType(c.type)).map((c) => c.name);
  return { x: dims[0] ?? columns[0]?.name ?? null, y: nums.slice(0, 1), series: dims[1] ?? null };
}

export function fmtKpi(v: number | string | null): string {
  if (v === null) return "—";
  if (typeof v === "string") return v;
  const abs = Math.abs(v);
  const digits = Number.isInteger(v) ? 0 : abs >= 100 ? 1 : abs >= 1 ? 2 : 4;
  return v.toLocaleString(undefined, { maximumFractionDigits: digits, minimumFractionDigits: 0 });
}

/** Every bar gets its name while there are few enough to read. Long names are written at an angle, and cut when they still do not fit. */
export function barLabels(categories: string[]): { interval?: number; hideOverlap?: boolean; rotate?: number; width?: number; overflow?: "truncate" } {
  if (categories.length > 24) return {};
  const longest = Math.max(0, ...categories.map((c) => c.length));
  const every = { interval: 0, hideOverlap: false };
  return longest * categories.length <= 70 ? every : { ...every, rotate: 35, width: 120, overflow: "truncate" };
}
