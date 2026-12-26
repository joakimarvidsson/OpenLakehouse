import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Metric } from "../api/types";
import { TableMetrics } from "../components/TableMetrics";
import { UseList } from "../components/TableUses";
import { chartOf } from "../lib/metrics";
import { MetricExplorer, MetricForm } from "./Metrics";

const role = vi.hoisted(() => ({ value: "engineer" }));
vi.mock("../lib/auth", () => ({
  useUser: () => ({ id: "u1", username: "u", role: role.value }),
  hasRole: (u: { role: string }, min: string) => {
    const order = ["viewer", "analyst", "engineer", "admin"];
    return order.indexOf(u.role) >= order.indexOf(min);
  },
}));

// There is no canvas in these tests. The browser tests look at a drawn chart.
vi.mock("echarts/core", async (original) => ({
  ...(await original<object>()),
  init: () => ({ setOption: vi.fn(), resize: vi.fn(), dispose: vi.fn() }),
}));

afterEach(() => vi.unstubAllGlobals());

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>,
  );
}

const METRIC: Metric = {
  name: "revenue",
  description: "Paid orders",
  table: "gld_sales.orders",
  expression: "SUM(amount)",
  filter: "",
  time_column: "day",
  dimensions: ["country"],
  unit: "EUR",
  dashboards: [],
  created_by: "eng",
  created_at: "2026-12-26T00:00:00Z",
  updated_by: null,
  updated_at: null,
};

const SCHEMA = {
  catalog: "lakehouse",
  tables: [
    {
      namespace: "gld_sales",
      table: "orders",
      columns: [
        { name: "day", type: "date" },
        { name: "country", type: "string" },
        { name: "amount", type: "double" },
      ],
    },
    {
      namespace: "gld_sales",
      table: "countries",
      columns: [
        { name: "code", type: "string" },
        { name: "region", type: "string" },
      ],
    },
  ],
};

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

function stub(answer: (url: string, body: Record<string, unknown>) => Response) {
  const calls: { url: string; method: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (url.includes("/sql/schema")) return json(SCHEMA);
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      calls.push({ url, method: init?.method ?? "GET", body });
      return answer(url, body);
    }),
  );
  return calls;
}

describe("MetricForm", () => {
  it("offers the table's columns and shows why a definition is refused", async () => {
    let refuse = true;
    const calls = stub(() => (refuse ? json({ detail: "Every column must be inside an aggregate" }, 422) : json(METRIC, 201)));
    const onSaved = vi.fn();
    wrap(<MetricForm onSaved={onSaved} onCancel={vi.fn()} />);
    const user = userEvent.setup();
    expect(screen.getByTestId("metric-save")).toBeDisabled();
    await user.type(screen.getByTestId("metric-name"), "revenue");
    await user.type(screen.getByTestId("metric-table"), "gld_sales.orders");
    await user.type(screen.getByTestId("metric-expression"), "amount");
    await user.click(await screen.findByLabelText("country"));
    await user.selectOptions(screen.getByTestId("metric-time"), "day");
    expect(screen.getByTestId("metric-time")).not.toHaveTextContent("amount");
    await user.click(screen.getByTestId("metric-save"));
    expect(await screen.findByTestId("metric-error")).toHaveTextContent("inside an aggregate");
    expect(onSaved).not.toHaveBeenCalled();
    refuse = false;
    await user.click(screen.getByTestId("metric-save"));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    expect(calls[1]).toMatchObject({
      url: "/api/metric-definitions",
      method: "POST",
      body: { name: "revenue", table: "gld_sales.orders", expression: "amount", time_column: "day", dimensions: ["country"] },
    });
  });

  it("splits by columns of another table, and keeps them when the metric is changed", async () => {
    const lookups = [{ table: "gld_sales.countries", on: "country", key: "code", columns: ["region"] }];
    const calls = stub(() => json(METRIC));
    const user = userEvent.setup();
    const { unmount } = wrap(<MetricForm metric={METRIC} onSaved={() => {}} onCancel={() => {}} />);
    await user.click(await screen.findByTestId("metric-add-lookup"));
    await user.type(screen.getByLabelText("Table with one row per key"), "gld_sales.countries");
    await user.selectOptions(screen.getByLabelText("Key in this metric’s table"), "country");
    await user.selectOptions(screen.getByLabelText("Key in the other table"), "code");
    await user.click(screen.getByLabelText("region"));
    await user.click(screen.getByTestId("metric-save"));
    await waitFor(() => expect(calls.find((c) => c.method === "PUT")?.body).toMatchObject({ dimensions: ["country"], lookups }));
    unmount();

    wrap(<MetricForm metric={{ ...METRIC, lookups }} onSaved={() => {}} onCancel={() => {}} />);
    await user.click(await screen.findByTestId("metric-save"));
    await waitFor(() => expect(calls.filter((c) => c.method === "PUT")).toHaveLength(2));
    expect(calls.filter((c) => c.method === "PUT")[1]?.body).toMatchObject({ lookups });
  });

  it("offers a column of another table to split by", async () => {
    stub(() => json({ metric: "revenue", unit: "EUR", description: "", sql: "SELECT 1", columns: [], rows: [[1]], truncated: false }));
    const lookups = [{ table: "gld_sales.countries", on: "country", key: "code", columns: ["region"] }];
    wrap(<MetricExplorer metric={{ ...METRIC, lookups }} />);
    expect(await screen.findByRole("option", { name: "region" })).toBeInTheDocument();
  });

  it("fills the form with a suggestion", async () => {
    const draft = { ...METRIC, name: "orders", expression: "COUNT(*)", description: "Number of orders" };
    const calls = stub(() => json({ metrics: [draft], rejected: [], model: "tiny:1b" }));
    wrap(<MetricForm onSaved={vi.fn()} onCancel={vi.fn()} />);
    const user = userEvent.setup();
    expect(screen.getByTestId("metric-suggest")).toBeDisabled();
    await user.type(screen.getByTestId("metric-table"), "gld_sales.orders");
    await waitFor(() => expect(screen.getByTestId("metric-suggest")).toBeEnabled());
    await user.click(screen.getByTestId("metric-suggest"));
    await user.click(await screen.findByRole("button", { name: "Use orders" }));
    expect(calls[0]).toMatchObject({ url: "/api/assistant/metrics", body: { table: "gld_sales.orders" } });
    expect(screen.getByTestId("metric-expression")).toHaveValue("COUNT(*)");
    expect(screen.getByLabelText("country")).toBeChecked();
  });

  it("changes a metric under its own name", async () => {
    const calls = stub(() => json(METRIC));
    wrap(<MetricForm metric={METRIC} onSaved={vi.fn()} onCancel={vi.fn()} />);
    const user = userEvent.setup();
    expect(screen.getByTestId("metric-name")).toBeDisabled();
    await user.type(screen.getByTestId("metric-filter"), "status = 'paid'");
    await user.click(screen.getByTestId("metric-save"));
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({ url: "/api/metric-definitions/revenue", method: "PUT", body: { filter: "status = 'paid'" } });
    expect(calls[0]!.body).not.toHaveProperty("created_by");
  });
});

describe("MetricExplorer", () => {
  it("shows the total, then the split that was asked for, with its SQL", async () => {
    const calls = stub((_url, body) =>
      (body.by as string[]).length
        ? json({ metric: "revenue", unit: "EUR", sql: "SELECT 2", columns: [{ name: "country", type: "VARCHAR" }, { name: "revenue", type: "DOUBLE" }], rows: [["SE", 30]], row_count: 1 })
        : json({ metric: "revenue", unit: "EUR", sql: "SELECT 1", columns: [{ name: "revenue", type: "DOUBLE" }], rows: [[35]], row_count: 1 }),
    );
    wrap(<MetricExplorer metric={METRIC} />);
    expect(await screen.findByTestId("metric-value")).toHaveTextContent("35EUR");
    const user = userEvent.setup();
    await user.selectOptions(screen.getByTestId("metric-by"), "country");
    await user.click(await screen.findByTestId("metric-as-table"));
    expect(screen.getByTestId("dashboard-chart")).toHaveTextContent("SE");
    expect(screen.getByTestId("metric-sql")).toHaveTextContent("SELECT 2");
    expect(calls.filter((c) => c.url.includes("/query")).at(-1)).toMatchObject({ url: "/api/metric-definitions/revenue/query", body: { by: ["country"], grain: null } });
  });

  it("puts what is shown on a dashboard", async () => {
    const board = { id: "d1", name: "Sales", can_edit: true, widgets: [{ position: { x: 0, y: 2, w: 6, h: 4 } }] };
    const calls = stub((url) =>
      url.endsWith("/query")
        ? json({ metric: "revenue", unit: "EUR", sql: "SELECT 1", columns: [{ name: "revenue", type: "DOUBLE" }], rows: [[35]], row_count: 1 })
        : url.endsWith("/dashboards")
          ? json([board, { ...board, id: "d2", name: "Not mine", can_edit: false }])
          : json(board),
    );
    wrap(<MetricExplorer metric={METRIC} />);
    const user = userEvent.setup();
    const select = await screen.findByTestId("metric-board");
    expect(select).not.toHaveTextContent("Not mine");
    await user.selectOptions(select, "Sales");
    await user.click(screen.getByTestId("metric-add"));
    expect(await screen.findByRole("link", { name: "Open Sales" })).toHaveAttribute("href", "/dashboards/d1");
    expect(calls.find((c) => c.url.endsWith("/widgets"))!.body).toMatchObject({
      metric: { name: "revenue", by: [], grain: null },
      chart: { type: "kpi", y: ["revenue"] },
      position: { y: 6 },
    });
  });

  it("asks for time only when the metric has a time column", () => {
    stub(() => json({}));
    wrap(<MetricExplorer metric={{ ...METRIC, time_column: null }} />);
    expect(screen.queryByTestId("metric-grain")).toBeNull();
  });
});

it("draws lines over time and bars for a split", () => {
  expect(chartOf("revenue", "month", "country")).toMatchObject({ type: "line", x: "month", y: ["revenue"], series: "country" });
  expect(chartOf("revenue", "", "country")).toMatchObject({ type: "bar", x: "country", series: null });
});

it("links a metric that uses a table", () => {
  wrap(<UseList uses={[{ kind: "metric", name: "revenue", columns: ["amount"] }]} />);
  expect(screen.getByRole("link", { name: "revenue" })).toHaveAttribute("href", "/metrics?metric=revenue");
  expect(screen.getByTestId("table-use")).toHaveTextContent("Metric: amount");
});

describe("TableMetrics", () => {
  afterEach(() => {
    role.value = "engineer";
  });

  it("lists the metrics of this table and leads to the form for it", async () => {
    stub(() => json([METRIC, { ...METRIC, name: "visits", table: "gld_web.visits" }]));
    wrap(<TableMetrics ns="gld_sales" table="orders" />);
    expect(await screen.findByRole("link", { name: "revenue" })).toHaveAttribute("href", "/metrics?metric=revenue");
    expect(screen.queryByText("visits")).not.toBeInTheDocument();
    expect(screen.getByTestId("table-define-metric")).toHaveAttribute("href", "/metrics?table=gld_sales.orders");
  });

  it("does not offer a viewer to define one", async () => {
    role.value = "viewer";
    stub(() => json([]));
    wrap(<TableMetrics ns="gld_sales" table="orders" />);
    expect(await screen.findByText("No metrics on this table")).toBeInTheDocument();
    expect(screen.queryByTestId("table-define-metric")).not.toBeInTheDocument();
  });
});
