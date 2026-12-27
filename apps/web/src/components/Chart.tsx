// Dashboard widget renderer (ADR-0020): Apache ECharts 6 (Apache-2.0), tree-shaken to the line/bar/scatter
// charts and the components we use, canvas renderer. KPI and table widgets are plain React.
import { BarChart, LineChart, MapChart, ScatterChart } from "echarts/charts";
import { GeoComponent, GridComponent, LegendComponent, TooltipComponent, VisualMapContinuousComponent } from "echarts/components";
import * as echarts from "echarts/core";
import { CanvasRenderer } from "echarts/renderers";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Cell, ChartSpec } from "../api/types";
import { barLabels, categoryData, colIndex, fmtKpi, kpiValue, label, missingFields, scatterData, SERIES_DARK, SERIES_LIGHT, type Column } from "../lib/charts";
import { useTheme } from "../lib/theme";
import { around, asOf, bounds, loadWorld, mapData, pointData, pointSize, scale, type World } from "../lib/worldMap";
import { ResultTable } from "./ResultTable";

echarts.use([LineChart, BarChart, ScatterChart, MapChart, GeoComponent, GridComponent, LegendComponent, TooltipComponent, VisualMapContinuousComponent, CanvasRenderer]);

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

// Far from the equator, a degree to the east is shorter than one to the north.
const flatten = ([[, north], [, south]]: ReturnType<typeof bounds>) => Math.max(0.5, Math.cos((((north + south) / 2) * Math.PI) / 180));

/** A circle at each latitude and longitude, as large as its value (ADR-0145). Red ones are below zero. */
function pointOption(spec: ChartSpec, columns: Column[], rows: Cell[][], dark: boolean): { option: echarts.EChartsCoreOption; note: string | null } | null {
  const d = pointData(spec, columns, rows);
  if (!d) return null;
  const ink = dark ? INK.dark : INK.light;
  const colors = dark ? SERIES_DARK : SERIES_LIGHT;
  const corners = around(d.points);
  const largest = d.points.length ? Math.abs(d.points[0]!.value[2]) : 0;
  const unit = echarts.format.encodeHTML(spec.y[0] ?? "");
  return {
    note: d.unknown ? `${d.unknown} ${d.unknown === 1 ? "row" : "rows"} without a place or a value: not on the map. The table shows all rows.` : null,
    option: {
      animation: false,
      textStyle: { color: ink.text, fontFamily: "inherit" },
      tooltip: {
        trigger: "item",
        backgroundColor: ink.surface,
        borderColor: ink.axis,
        textStyle: { color: ink.text },
        confine: true,
        formatter: ({ name, value }: { name: string; value?: number[] }) =>
          value ? `${echarts.format.encodeHTML(name)}<br/>${unit}: <b>${fmtKpi(value[2]!)}</b>` : "",
      },
      geo: {
        map: "points",
        left: 0,
        right: 0,
        top: 0,
        bottom: 0,
        preserveAspect: "contain",
        boundingCoords: corners,
        aspectScale: flatten(corners),
        silent: true,
        itemStyle: { areaColor: ink.grid, borderColor: ink.surface, borderWidth: 0.5 },
      },
      series: [
        {
          type: "scatter",
          coordinateSystem: "geo",
          symbolSize: (v: number[]) => pointSize(v[2]!, largest),
          itemStyle: { opacity: 0.6, borderColor: ink.surface, borderWidth: 1 },
          emphasis: { itemStyle: { opacity: 1, borderColor: ink.text } },
          data: d.points.map((p) => ({ ...p, itemStyle: { color: p.value[2] < 0 ? colors[7] : colors[0] } })),
        },
      ],
    },
  };
}

const register = (name: string, world: World) =>
  echarts.registerMap(name, { type: "FeatureCollection", features: world.countries } as unknown as Parameters<typeof echarts.registerMap>[1]);

/** Countries, states or counties in the colour of their value (ADR-0133, ADR-0142, ADR-0192). Those without one stay gray. */
function mapOption(spec: ChartSpec, columns: Column[], rows: Cell[][], dark: boolean, whole: World): { option: echarts.EChartsCoreOption; note: string | null } {
  const ink = dark ? INK.dark : INK.light;
  let [world, map] = [whole, spec.places ?? "countries"] as [World, string];
  if (spec.places === "us_counties") {
    const { world: then, kind } = asOf(whole, rows.map((r) => label(r[colIndex(columns, spec.x)])));
    [world, map] = [then, `us_counties ${kind}`];
    if (!echarts.getMap(map)) register(map, world);
  }
  const d = mapData(spec, columns, rows, world);
  const [topLeft, bottomRight] = bounds(world, d.values.map((v) => v.name));
  const { min, max, colors, cut } = scale(d.values.length ? d.values.map((v) => v.value) : [0], dark, spec.middle ?? 0);
  const titles = new Map(world.countries.map((c) => [c.properties.name, c.properties.title]));
  const unit = echarts.format.encodeHTML(spec.y[0] ?? "");
  return {
    note: d.unknown.length
      ? `Not on the map: ${d.unknown.slice(0, 3).join(", ")}${d.unknown.length > 3 ? ` and ${d.unknown.length - 3} more` : ""}. The table shows all rows.`
      : null,
    option: {
      animation: false,
      textStyle: { color: ink.text, fontFamily: "inherit" },
      tooltip: {
        trigger: "item",
        backgroundColor: ink.surface,
        borderColor: ink.axis,
        textStyle: { color: ink.text },
        confine: true,
        formatter: ({ name, value }: { name: string; value?: number }) =>
          `${echarts.format.encodeHTML(titles.get(name) ?? name)}<br/>${unit}: <b>${typeof value === "number" && Number.isFinite(value) ? fmtKpi(value) : "no value"}</b>`,
      },
      visualMap: {
        type: "continuous",
        min,
        max,
        inRange: { color: colors },
        orient: "horizontal",
        left: 0,
        bottom: 0,
        itemWidth: 10,
        itemHeight: 110,
        calculable: false,
        text: [`${cut.max ? "≥ " : ""}${fmtKpi(max)}`, `${cut.min ? "≤ " : ""}${fmtKpi(min)}`],
        textStyle: { color: ink.muted },
      },
      series: [
        {
          type: "map",
          map,
          left: 0,
          right: 0,
          top: 0,
          bottom: 24, // room for the legend
          preserveAspect: "contain",
          boundingCoords: [topLeft, bottomRight],
          aspectScale: world.fixed ? 1 : flatten([topLeft, bottomRight]),
          selectedMode: false,
          itemStyle: { areaColor: ink.grid, borderColor: ink.surface, borderWidth: spec.places === "us_counties" ? 0.2 : 0.5 },
          emphasis: { label: { show: false }, itemStyle: { areaColor: "inherit", borderColor: ink.text, borderWidth: 1.5 } },
          data: d.values,
        },
      ],
    },
  };
}

function MapWidget({ spec, columns, rows }: { spec: ChartSpec; columns: Column[]; rows: Cell[][] }) {
  const { theme } = useTheme();
  const [world, setWorld] = useState<World | null>(null);
  const [failed, setFailed] = useState(false);
  const places = spec.places ?? "countries";
  useEffect(() => {
    let here = true;
    loadWorld(places)
      .then((w) => {
        register(places, w);
        if (here) setWorld(w);
      })
      .catch(() => here && setFailed(true));
    return () => {
      here = false;
    };
  }, [places]);
  const built = useMemo(() => {
    if (!world) return null;
    const dark = theme === "dark";
    return places === "points" ? (pointOption(spec, columns, rows, dark) ?? "no place") : mapOption(spec, columns, rows, dark, world);
  }, [spec, columns, rows, theme, world, places]);
  if (failed) {
    return (
      <div className="err small" role="alert">
        The map could not be loaded. Reload the page, or switch to the table.
      </div>
    );
  }
  if (!built) return <p className="muted small">Loading the map…</p>;
  if (built === "no place") {
    return (
      <div className="err small" data-testid="widget-field-error">
        A map of points needs the columns latitude and longitude in the query.
      </div>
    );
  }
  return (
    <>
      <Canvas spec={spec} option={built.option} />
      {built.note && (
        <p className="muted small chart-note" data-testid="chart-not-on-map">
          {built.note}
        </p>
      )}
    </>
  );
}

function EChart({ spec, columns, rows, quiet }: { spec: ChartSpec; columns: Column[]; rows: Cell[][]; quiet?: string[] }) {
  const { theme } = useTheme();
  const built = useMemo(() => buildOption(spec, columns, rows, theme === "dark", quiet), [spec, columns, rows, theme, quiet]);
  return (
    <>
      <Canvas spec={spec} option={built.option} />
      {built.hidden > 0 && (
        <p className="muted small chart-note" data-testid="chart-hidden-series">
          {built.hidden} more series not drawn (8 colours max). Narrow it with a parameter or switch to the table.
        </p>
      )}
    </>
  );
}

function Canvas({ spec, option }: { spec: ChartSpec; option: echarts.EChartsCoreOption }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const chart = echarts.init(el, undefined, { renderer: "canvas" });
    let drawn = false;
    // A map cannot be drawn into nothing: a chart that is hidden waits until it has a size.
    const draw = () => {
      if (spec.type === "map" && !(el.clientWidth && el.clientHeight)) return;
      chart.resize();
      if (!drawn) chart.setOption(option);
      drawn = true;
    };
    draw();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(draw) : null;
    ro?.observe(el);
    return () => {
      ro?.disconnect();
      chart.dispose();
    };
  }, [option, spec.type]);
  const points = option.series ? (option.series as { data: unknown[] }[]).reduce((n, s) => n + s.data.length, 0) : 0;
  return (
    <div
      ref={ref}
      className="chart-canvas"
      data-testid="dashboard-chart"
      data-chart-type={spec.type}
      data-points={points}
      role="img"
      aria-label={`${spec.type === "map" ? "map" : `${spec.type} chart`} of ${spec.y.join(", ")} by ${spec.x ?? ""}${spec.series ? ` per ${spec.series}` : ""}`}
    />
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
  if (spec.type === "map") return <MapWidget key={spec.places ?? "countries"} spec={spec} columns={columns} rows={rows} />;
  return <EChart spec={spec} columns={columns} rows={rows} quiet={quiet} />;
}
