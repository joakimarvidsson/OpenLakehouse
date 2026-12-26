// Dashboard widget renderer (ADR-0020): Apache ECharts 6 (Apache-2.0), tree-shaken to the line/bar/scatter
// charts and the components we use, canvas renderer. KPI and table widgets are plain React.
import { BarChart, LineChart, ScatterChart } from "echarts/charts";
import { GridComponent, LegendComponent, TooltipComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { useEffect, useMemo, useRef } from "react";
import type { Cell, ChartSpec } from "../api/types";
import { barLabels, categoryData, fmtKpi, kpiValue, missingFields, scatterData, SERIES_DARK, SERIES_LIGHT, type Column } from "../lib/charts";
import { useTheme } from "../lib/theme";
import { ResultTable } from "./ResultTable";

echarts.use([LineChart, BarChart, ScatterChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer]);

const INK = {
  light: { text: "#17202a", muted: "#5b6672", grid: "#e6e9ed", axis: "#c3c9d0", surface: "#ffffff" },
  dark: { text: "#e6edf3", muted: "#9aa7b4", grid: "#22303b", axis: "#3a4955", surface: "#151e26" },
};

function buildOption(spec: ChartSpec, columns: Column[], rows: Cell[][], dark: boolean, quiet?: string[]): { option: echarts.EChartsCoreOption; hidden: number } {
  const ink = dark ? INK.dark : INK.light;
  const palette = dark ? SERIES_DARK : SERIES_LIGHT;
  const axisCommon = {
    axisLine: { lineStyle: { color: ink.axis } },
    axisTick: { show: false },
    axisLabel: { color: ink.muted, hideOverlap: true },
    splitLine: { lineStyle: { color: ink.grid } },
  };
  const base = {
    color: palette,
    animation: false,
    grid: { left: 8, right: 16, top: 36, bottom: 8, containLabel: true },
    textStyle: { color: ink.text, fontFamily: "inherit" },
    tooltip: {
      trigger: spec.type === "scatter" ? "item" : "axis",
      axisPointer: { type: spec.type === "bar" ? "shadow" : "line" },
      backgroundColor: ink.surface,
      borderColor: ink.axis,
      textStyle: { color: ink.text },
      confine: true,
    },
  };
  if (spec.type === "scatter") {
    const d = scatterData(spec, columns, rows);
    return {
      hidden: d.hiddenSeries,
      option: {
        ...base,
        grid: { ...base.grid, bottom: 28 }, // room for the name of the axis
        legend: { show: d.series.length > 1, top: 0, textStyle: { color: ink.muted }, type: "scroll" },
        xAxis: { type: "value", name: spec.x ?? "", nameLocation: "middle", nameGap: 26, nameTextStyle: { color: ink.muted }, scale: true, ...axisCommon, splitLine: { show: false } },
        yAxis: { type: "value", scale: true, ...axisCommon },
        series: d.series.map((s) => ({
          type: "scatter",
          name: s.name,
          data: s.data.map((value, i) => ({ value, name: s.names[i] })),
          dimensions: [spec.x ?? "x", spec.y[0] ?? "y"],
          encode: { x: 0, y: 1, tooltip: [0, 1] },
          symbolSize: 8,
          itemStyle: { borderColor: ink.surface, borderWidth: 2 },
        })),
      },
    };
  }
  const d = categoryData(spec, columns, rows);
  const many = d.categories.length > 60;
  return {
    hidden: d.hiddenSeries,
    option: {
      ...base,
      legend: { show: d.series.length > 1, top: 0, textStyle: { color: ink.muted }, type: "scroll" },
      xAxis: {
        type: "category",
        data: d.categories,
        boundaryGap: spec.type === "bar",
        ...axisCommon,
        axisLabel: { ...axisCommon.axisLabel, ...(spec.type === "bar" ? barLabels(d.categories) : {}) },
        splitLine: { show: false },
      },
      yAxis: { type: "value", scale: spec.type !== "bar", ...axisCommon },
      series: d.series.map((s) =>
        spec.type === "bar"
          ? {
              type: "bar",
              name: s.name,
              data: s.data,
              stack: spec.stacked ? "total" : undefined,
              barMaxWidth: 28,
              itemStyle: { borderRadius: spec.stacked ? 0 : [4, 4, 0, 0], borderColor: ink.surface, borderWidth: d.series.length > 1 ? 1 : 0 },
            }
          : {
              type: "line",
              name: s.name,
              data: s.data,
              showSymbol: !many && !quiet?.includes(s.name),
              symbolSize: 8,
              lineStyle: quiet?.includes(s.name) ? { width: 1.5, type: "dashed" } : { width: 2 },
              ...(quiet?.includes(s.name) ? { color: ink.muted } : {}),
              stack: spec.stacked ? "total" : undefined,
              areaStyle: spec.type === "area" ? { opacity: 0.18 } : undefined,
              connectNulls: false,
            },
      ),
    },
  };
}

function EChart({ spec, columns, rows, quiet }: { spec: ChartSpec; columns: Column[]; rows: Cell[][]; quiet?: string[] }) {
  const ref = useRef<HTMLDivElement>(null);
  const { theme } = useTheme();
  const built = useMemo(() => buildOption(spec, columns, rows, theme === "dark", quiet), [spec, columns, rows, theme, quiet]);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    chart.setOption(built.option);
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(() => chart.resize()) : null;
    ro?.observe(el);
    return () => {
      ro?.disconnect();
      chart.dispose();
    };
  }, [built]);
  const points = built.option.series ? (built.option.series as { data: unknown[] }[]).reduce((n, s) => n + s.data.length, 0) : 0;
  return (
    <>
      <div
        ref={ref}
        className="chart-canvas"
        data-testid="dashboard-chart"
        data-chart-type={spec.type}
        data-points={points}
        role="img"
        aria-label={`${spec.type} chart of ${spec.y.join(", ")} by ${spec.x ?? ""}${spec.series ? ` per ${spec.series}` : ""}`}
      />
      {built.hidden > 0 && (
        <p className="muted small chart-note" data-testid="chart-hidden-series">
          {built.hidden} more series not drawn (8 colours max). Narrow it with a parameter or switch to the table.
        </p>
      )}
    </>
  );
}

/** ``quiet`` names the series that are drawn as thin dashed lines, such as the range of a forecast. */
export function WidgetChart({ spec, columns, rows, asTable, quiet }: { spec: ChartSpec; columns: Column[]; rows: Cell[][]; asTable?: boolean; quiet?: string[] }) {
  if (asTable || spec.type === "table") {
    return <ResultTable columns={columns} rows={rows} maxRows={500} testId="dashboard-chart" />;
  }
  const missing = missingFields(spec, columns);
  if (missing.length) {
    return (
      <div className="err small" role="alert" data-testid="widget-field-error">
        The result has no column {missing.map((m) => `“${m}”`).join(", ")}. Edit the widget's fields.
      </div>
    );
  }
  if (spec.type === "kpi") {
    const v = kpiValue(spec, columns, rows);
    return (
      <div className="kpi" data-testid="dashboard-chart" data-chart-type="kpi" data-value={v ?? ""}>
        <span className="kpi-value tabular">{fmtKpi(v)}</span>
        <span className="kpi-label muted small">
          {spec.aggregation && spec.aggregation !== "none" ? `${spec.aggregation} of ` : ""}
          {spec.y[0]}
        </span>
      </div>
    );
  }
  return <EChart spec={spec} columns={columns} rows={rows} quiet={quiet} />;
}
