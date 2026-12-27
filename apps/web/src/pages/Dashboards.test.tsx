import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { WidgetChart } from "../components/Chart";
import { draftToWidget, initialParams } from "./Dashboards";

describe("dashboard helpers", () => {
  it("turns the widget form into an API payload placed below existing widgets", () => {
    const w = draftToWidget(
      { title: " Close ", source: "sql", sql: "SELECT 1", savedId: "", metric: "", by: "", grain: "", since: "", until: "", engine: "duckdb", type: "line", x: "d", y: "close, open", series: "symbol", aggregation: "none", places: "countries", w: 12, h: 4 },
      7,
    );
    expect(w).toEqual({
      title: "Close",
      sql: "SELECT 1",
      saved_query_id: null,
      metric: null,
      engine: "duckdb",
      chart: { type: "line", x: "d", y: ["close", "open"], series: "symbol", aggregation: "none" },
      position: { x: 0, y: 7, w: 12, h: 4 },
    });
    const kpi = draftToWidget(
      { title: "n", source: "saved", sql: "", savedId: "abc", metric: "", by: "", grain: "", since: "", until: "", engine: "duckdb", type: "kpi", x: "", y: "n", series: "", aggregation: "sum", places: "countries", w: 3, h: 4 },
      0,
    );
    expect(kpi.sql).toBeNull();
    expect(kpi.saved_query_id).toBe("abc");
    expect(kpi.position?.h).toBe(2);
  });

  it("says which places a map colours, and other charts do not", () => {
    const d = { title: "Failures", source: "sql", sql: "SELECT 1", savedId: "", metric: "", by: "", grain: "", since: "", until: "", engine: "duckdb", x: "state", y: "n", series: "", aggregation: "none", places: "us_states", w: 6, h: 4 } as const;
    expect(draftToWidget({ ...d, type: "map" }, 0).chart).toMatchObject({ type: "map", places: "us_states" });
    expect(draftToWidget({ ...d, type: "bar" }, 0).chart).not.toHaveProperty("places");
    expect(draftToWidget({ ...d, type: "map", middle: "100" }, 0).chart).toMatchObject({ middle: 100 });
    expect(draftToWidget({ ...d, type: "map", middle: "" }, 0).chart).not.toHaveProperty("middle");
  });

  it("sends a metric with its period, and no SQL", () => {
    const w = draftToWidget(
      { title: "Revenue", source: "metric", sql: "SELECT 1", savedId: "", metric: "revenue", by: "country", grain: "month", since: "$start_date", until: "", engine: "trino", type: "line", x: "month", y: "revenue", series: "country", aggregation: "none", places: "countries", w: 6, h: 4 },
      0,
    );
    expect(w).toMatchObject({ sql: null, saved_query_id: null, engine: "duckdb" });
    expect(w.metric).toEqual({ name: "revenue", by: ["country"], grain: "month", since: "$start_date", until: null });
  });

  it("starts parameters from their defaults", () => {
    expect(
      initialParams([
        { name: "symbol", type: "string", default: "" },
        { name: "from", type: "date", default: "2024-01-01" },
        { name: "flag", type: "boolean" },
      ]),
    ).toEqual({ symbol: "", from: "2024-01-01", flag: false });
  });
});

describe("WidgetChart", () => {
  const cols = [{ name: "n", type: "BIGINT" }];
  it("renders a KPI from the first row", () => {
    render(<WidgetChart spec={{ type: "kpi", y: ["n"], aggregation: "none" }} columns={cols} rows={[[1041]]} />);
    expect(screen.getByTestId("dashboard-chart")).toHaveAttribute("data-value", "1041");
  });

  it("renders tables and explains missing fields", () => {
    const { rerender } = render(<WidgetChart spec={{ type: "table", y: [], aggregation: "none" }} columns={cols} rows={[[1], [2]]} />);
    expect(screen.getByTestId("dashboard-chart").querySelectorAll("tbody tr")).toHaveLength(2);
    rerender(<WidgetChart spec={{ type: "bar", x: "day", y: ["n"], aggregation: "none" }} columns={cols} rows={[[1]]} />);
    expect(screen.getByTestId("widget-field-error")).toHaveTextContent("day");
  });

  it("draws a map and names what is not on it", async () => {
    const columns = [{ name: "country", type: "VARCHAR" }, ...cols];
    const rows = [["SWE", 1], ["Norway", 2], ["World", 3]];
    render(<WidgetChart spec={{ type: "map", x: "country", y: ["n"], aggregation: "none" }} columns={columns} rows={rows} />);
    expect(await screen.findByRole("img", { name: "map of n by country" }, { timeout: 5000 })).toHaveAttribute("data-points", "2");
    expect(screen.getByTestId("chart-not-on-map")).toHaveTextContent("Not on the map: World. The table shows all rows.");
  });

  it("draws points, and asks for coordinates when the query has none", async () => {
    const spec = { type: "map", places: "points", x: "city", aggregation: "none" } as const;
    const columns = [{ name: "city", type: "VARCHAR" }, { name: "latitude", type: "DOUBLE" }, { name: "longitude", type: "DOUBLE" }, ...cols];
    const rows = [["Kiruna", 67.9, 20.2, 3], ["Malmö", 55.6, 13, 5], ["Nowhere", null, null, 1]];
    const { rerender } = render(<WidgetChart spec={{ ...spec, y: ["n"] }} columns={columns} rows={rows} />);
    expect(await screen.findByRole("img", { name: "map of n by city" }, { timeout: 5000 })).toHaveAttribute("data-points", "2");
    expect(screen.getByTestId("chart-not-on-map")).toHaveTextContent("1 row without a place or a value: not on the map.");
    rerender(<WidgetChart spec={{ ...spec, y: ["n"] }} columns={[columns[0]!, columns[3]!]} rows={[["Kiruna", 3]]} />);
    expect(await screen.findByTestId("widget-field-error")).toHaveTextContent("latitude and longitude");
  });

  it("changes from a map of countries to one of the states", async () => {
    const columns = [{ name: "place", type: "VARCHAR" }, ...cols];
    const rows = [["CA", 1], ["TX", 2], ["SE", 3]];
    const spec = { type: "map", x: "place", y: ["n"], aggregation: "none" } as const;
    const { rerender } = render(<WidgetChart spec={{ ...spec, y: ["n"] }} columns={columns} rows={rows} />);
    await screen.findByRole("img", { name: "map of n by place" }, { timeout: 5000 });
    expect(screen.getByTestId("chart-not-on-map")).toHaveTextContent("Not on the map: TX.");
    rerender(<WidgetChart spec={{ ...spec, y: ["n"], places: "us_states" }} columns={columns} rows={rows} />);
    expect(await screen.findByText(/Not on the map: SE\./, undefined, { timeout: 5000 })).toBeInTheDocument();
    expect(screen.getByTestId("dashboard-chart")).toHaveAttribute("data-points", "2");
  });
});
