import { describe, expect, it } from "vitest";
import type { ChartSpec } from "../api/types";
import { aggregate, barLabels, categoryData, fmtKpi, kpiValue, MAX_SERIES, missingFields, scatterData, suggestChart, toNumber } from "./charts";

const cols = [
  { name: "trade_date", type: "DATE" },
  { name: "symbol", type: "VARCHAR" },
  { name: "close", type: "DOUBLE" },
];
const rows = [
  ["2024-01-02", "AAA", 10],
  ["2024-01-02", "BBB", 20],
  ["2024-01-03", "AAA", 11],
  ["2024-01-03", "BBB", 19],
  ["2024-01-04", "AAA", 12],
];
const spec = (s: Partial<ChartSpec>): ChartSpec => ({ type: "line", y: [], aggregation: "none", ...s });

describe("chart data", () => {
  it("pivots a series column into one line per value, keeping SQL order and gaps", () => {
    const d = categoryData(spec({ x: "trade_date", y: ["close"], series: "symbol" }), cols, rows);
    expect(d.categories).toEqual(["2024-01-02", "2024-01-03", "2024-01-04"]);
    expect(d.series).toEqual([
      { name: "AAA", data: [10, 11, 12] },
      { name: "BBB", data: [20, 19, null] },
    ]);
    expect(d.hiddenSeries).toBe(0);
  });

  it("aggregates repeated x values", () => {
    expect(categoryData(spec({ type: "bar", x: "trade_date", y: ["close"], aggregation: "sum" }), cols, rows).series[0]!.data).toEqual([30, 30, 12]);
    expect(categoryData(spec({ type: "bar", x: "symbol", y: ["close"], aggregation: "avg" }), cols, rows).series[0]!.data).toEqual([11, 19.5]);
    expect(aggregate([1, null, 3], "count")).toBe(3);
    expect(aggregate([null], "max")).toBeNull();
  });

  it("never cycles colours: series past the palette are reported, not drawn", () => {
    const many = Array.from({ length: 12 }, (_, i) => ["d", `S${i}`, i]);
    const d = categoryData(spec({ x: "trade_date", y: ["close"], series: "symbol" }), cols, many);
    expect(d.series).toHaveLength(MAX_SERIES);
    expect(d.hiddenSeries).toBe(12 - MAX_SERIES);
  });

  it("builds scatter points from numeric columns only", () => {
    const d = scatterData(spec({ type: "scatter", x: "close", y: ["close"] }), cols, [...rows, ["x", "C", "n/a"]]);
    expect(d.series[0]!.data).toHaveLength(5);
    expect(d.series[0]!.names.slice(0, 2)).toEqual(["AAA", "BBB"]); // which point is which
    const split = scatterData(spec({ type: "scatter", x: "close", y: ["close"], series: "symbol" }), cols, rows);
    expect(split.series[0]!.names[0]).toBe(""); // the legend says it already
  });

  it("computes KPI values and formats them", () => {
    expect(kpiValue(spec({ type: "kpi", y: ["close"] }), cols, rows)).toBe(10);
    expect(kpiValue(spec({ type: "kpi", y: ["close"], aggregation: "max" }), cols, rows)).toBe(20);
    expect(kpiValue(spec({ type: "kpi", y: ["close"] }), cols, [])).toBeNull();
    const one = (name: string, type: string, v: string | number) => fmtKpi(kpiValue(spec({ type: "kpi", y: [name] }), [{ name, type }], [[v]]));
    expect(one("warmest_year", "INTEGER", 2024)).toBe("2024");
    expect(one("year", "VARCHAR", "2024")).toBe("2024");
    expect(one("total", "DECIMAL(18,2)", "2024.50")).toBe((2024.5).toLocaleString());
    expect(fmtKpi(1234)).toBe((1234).toLocaleString());
    expect(fmtKpi(null)).toBe("—");
  });

  it("reports fields missing from the result and suggests a starting chart", () => {
    expect(missingFields(spec({ x: "day", y: ["close"] }), cols)).toEqual(["day"]);
    expect(missingFields(spec({ type: "table" }), cols)).toEqual([]);
    expect(suggestChart(cols)).toEqual({ x: "trade_date", y: ["close"], series: "symbol" });
    expect(toNumber("1.5")).toBe(1.5);
    expect(toNumber("")).toBeNull();
    expect(toNumber({ a: 1 })).toBeNull();
  });
});

describe("barLabels", () => {
  it("names every bar while there are few, and writes long names at an angle", () => {
    expect(barLabels(["AT", "BE", "CH"])).toEqual({ interval: 0, hideOverlap: false });
    expect(barLabels(["Energy", "Metals and minerals", "Precious metals", "Other raw materials"])).toMatchObject({ interval: 0, rotate: 35, overflow: "truncate" });
    expect(barLabels([])).toMatchObject({ interval: 0 });
  });

  it("leaves many bars to the chart, which hides names that overlap", () => {
    expect(barLabels(Array.from({ length: 25 }, (_, i) => `c${i}`))).toEqual({});
  });
});
