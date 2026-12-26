import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { ActionRequest } from "../api/types";

const role = { current: "engineer" };
vi.mock("../lib/auth", () => ({
  useUser: () => ({ username: "ana", role: role.current }),
  hasRole: (u: { role: string }, min: string) =>
    ["viewer", "analyst", "engineer", "admin"].indexOf(u.role) >= ["viewer", "analyst", "engineer", "admin"].indexOf(min),
}));

import { AppRequests, describeRequest, describeTest } from "./AppRequests";

afterEach(() => {
  vi.unstubAllGlobals();
  role.current = "engineer";
});

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const RUN: ActionRequest = {
  id: "r1",
  kind: "pipeline_run",
  client: "Example Agent",
  requester: "ana",
  payload: { pipeline: "daily_prices", params: { days: 3 } },
  reason: "prices are stale",
  status: "pending",
  created_at: "2026-12-18T10:00:00Z",
  expires_at: "2026-12-19T10:00:00Z",
  decided_at: null,
  result: null,
};
const DOCS: ActionRequest = {
  ...RUN,
  id: "r2",
  kind: "table_docs",
  payload: { namespace: "gld_markets", table: "daily_close", comment: "Daily closes", columns: { close_usd: "USD" } },
};

const SCHEDULE: ActionRequest = {
  ...RUN,
  id: "r3",
  kind: "schedule",
  payload: { name: "prices daily", pipeline: "daily_prices", cron: "0 6 * * 1-5", timezone: "UTC", params: {}, next_run_at: "2026-12-21T06:00:00+00:00" },
};
const TESTS: ActionRequest = {
  ...RUN,
  id: "r4",
  kind: "model_tests",
  payload: {
    project: "markets",
    model: "daily_close",
    tests: [
      { type: "unique", column: "symbol" },
      { type: "expression", expression: "close_usd >= 0", warn_only: true },
    ],
  },
};
const MODEL: ActionRequest = {
  ...RUN,
  id: "r5",
  kind: "sql_model",
  payload: { project: "sales", name: "customer_revenue", sql: "SELECT customer FROM t", description: "Per customer" },
};
const COLUMNS: ActionRequest = {
  ...RUN,
  id: "r9",
  kind: "table_columns",
  payload: {
    namespace: "gld_markets",
    table: "daily_close",
    schema_id: 0,
    changes: [{ op: "rename", name: "close_usd", to: "close" }],
    used_by: [{ kind: "saved_query", name: "Closes", id: "q1", columns: ["close_usd"] }],
    written_by: ["loader"],
  },
};
const METRIC: ActionRequest = {
  ...RUN,
  id: "r10",
  kind: "metric",
  payload: {
    metric: { name: "revenue", description: "", table: "s.t", expression: "SUM(a)", filter: "b > 0", time_column: null, dimensions: [], unit: "" },
    before: { name: "revenue", description: "", table: "s.t", expression: "SUM(a)", filter: "", time_column: null, dimensions: [], unit: "" },
    dashboards: ["Sales"],
  },
};
const BOARD: ActionRequest = {
  ...RUN,
  id: "r6",
  kind: "dashboard",
  payload: { name: "Sales", description: "", widgets: [{ title: "Total", sql: "SELECT 1 AS n", chart: { type: "kpi", y: ["n"] } }] },
};

function renderIt() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AppRequests />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const EDIT: ActionRequest = {
  ...RUN,
  id: "r7",
  kind: "model_edit",
  payload: {
    project: "geo",
    name: "by_nation",
    base_sql: "SELECT nation\nFROM t",
    sql: "SELECT country\nFROM t",
    removed_columns: ["nation"],
    broken_tests: [],
    used_by: [],
  },
};

const PROJECT: ActionRequest = {
  ...RUN,
  id: "r8",
  kind: "project_files",
  payload: {
    project: "geo",
    files: { "models/by_nation.sql": "SELECT country\nFROM t\n", "notebooks/map.py": "import marimo\n" },
    base: { "models/by_nation.sql": "SELECT nation\nFROM t\n", "notebooks/map.py": null },
    changes: [
      { kind: "model", name: "by_nation", action: "update", changes: ["sql"] },
      { kind: "notebook", name: "map", action: "create", changes: [] },
    ],
    breaks: [{ model: "by_nation", removed_columns: ["nation"], broken_tests: [], used_by: [{ kind: "pipeline", name: "maps", columns: null }] }],
  },
};

describe("Requests from connected apps", () => {
  it("shows changes to a project file by file and approves them together", async () => {
    let pending = [PROJECT];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method !== "POST") return json(pending);
        pending = [];
        return json({ ...PROJECT, status: "approved", result: { project: "geo", changed: 2, models: ["by_nation"] } });
      }),
    );
    renderIt();
    expect(await screen.findByText("Make 2 changes to project geo")).toBeInTheDocument();
    expect(screen.getByText("by_nation").closest("li")).toHaveTextContent("Changed: model by_nation (sql)");
    expect(screen.getByText("map").closest("li")).toHaveTextContent("New: notebook map");
    expect(screen.getByText(/This removes nation from the table of by_nation/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "maps" })).toBeInTheDocument();
    expect(screen.getAllByTestId("project-change-file")).toHaveLength(2);
    expect(screen.getByText(/^\+ SELECT country/)).toHaveClass("diff-add");
    expect(screen.getByText("import marimo")).toBeInTheDocument();
    await userEvent.click(screen.getByTestId("app-request-approve-r8"));
    expect(await screen.findByTestId("app-request-result")).toHaveTextContent("Saved. What was replaced is in the history");
    expect(screen.getByTestId("build-now")).toHaveAttribute("title", "Builds by_nation and the models that depend on it");
  });

  it("shows a change to a SQL model as a diff with what it breaks", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json([EDIT])));
    renderIt();
    expect(await screen.findByText("Change SQL model by_nation in project geo")).toBeInTheDocument();
    expect(screen.getByText(/^\+ SELECT country/)).toHaveClass("diff-add");
    expect(screen.getByText(/^- SELECT nation/)).toHaveClass("diff-del");
    expect(screen.getByText(/This removes nation from the table/)).toBeInTheDocument();
  });

  it("describes requests", () => {
    expect(describeRequest(RUN)).toBe('Start pipeline daily_prices with {"days":3}');
    expect(describeRequest(DOCS)).toBe("Update the table description and 1 column description of gld_markets.daily_close");
    expect(describeRequest(SCHEDULE)).toBe("Schedule pipeline daily_prices as “prices daily” (0 6 * * 1-5, UTC)");
    expect(describeRequest(TESTS)).toBe("Add 2 data tests to model markets/daily_close");
    expect(describeTest({ type: "min_rows", min_rows: 5 })).toBe("at least 5 rows");
    expect(describeTest({ type: "accepted_values", column: "side", values: ["buy", "sell"] })).toBe('side in ["buy","sell"]');
  });

  it("renders nothing without pending requests", async () => {
    const f = vi.fn(async () => json([]));
    vi.stubGlobal("fetch", f);
    renderIt();
    await waitFor(() => expect(f).toHaveBeenCalled());
    expect(screen.queryByTestId("app-requests")).not.toBeInTheDocument();
  });

  it("approves a run and links to it, and rejects another", async () => {
    let pending = [RUN, DOCS];
    const posts: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          posts.push(url);
          const id = url.includes("/r1/") ? "r1" : "r2";
          pending = pending.filter((r) => r.id !== id);
          if (url.endsWith("/approve")) return json({ ...RUN, status: "approved", result: { run_id: "run-9" } });
          return json({ ...DOCS, status: "rejected" });
        }
        expect(url).toContain("status=pending");
        return json(pending);
      }),
    );
    renderIt();
    expect(await screen.findByTestId("app-request-r1")).toHaveTextContent("prices are stale");
    expect(screen.getByTestId("app-request-r2")).toHaveTextContent("close_usd");
    await userEvent.click(screen.getByTestId("app-request-approve-r1"));
    expect(await screen.findByRole("link", { name: "Open the run" })).toHaveAttribute("href", "/pipelines/runs/run-9");
    await userEvent.click(screen.getByTestId("app-request-reject-r2"));
    await waitFor(() => expect(screen.getByTestId("app-request-result")).toHaveTextContent("Rejected"));
    expect(posts.map((u) => u.replace(/^.*\/api/, ""))).toEqual(["/actions/r1/approve", "/actions/r2/reject"]);
  });

  it("shows what a schedule and data tests would add", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json([SCHEDULE, TESTS])));
    renderIt();
    expect(await screen.findByTestId("app-request-r3")).toHaveTextContent("First run: 2026-12-21T06:00:00+00:00");
    const tests = screen.getByTestId("app-request-r4");
    expect(tests).toHaveTextContent("unique(symbol)");
    expect(tests).toHaveTextContent("expression: close_usd >= 0 (warn only)");
  });

  it("approves with always allow", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          bodies.push(init.body ? JSON.parse(String(init.body)) : null);
          return json({ ...RUN, status: "approved", result: { run_id: "run-9" } });
        }
        return json([RUN, DOCS]);
      }),
    );
    renderIt();
    await userEvent.click(await screen.findByTestId("app-request-always-r1"));
    expect(screen.queryByTestId("app-request-always-r2")).not.toBeInTheDocument(); // table docs: no rule
    await userEvent.click(screen.getByTestId("app-request-approve-r1"));
    await waitFor(() => expect(bodies).toEqual([{ always_allow: true }]));
  });

  it("shows what a change of columns breaks, and links to the table", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_: unknown, init?: RequestInit) => json(init?.method === "POST" ? { ...COLUMNS, status: "approved", result: {} } : [COLUMNS])),
    );
    renderIt();
    expect(await screen.findByText("Change the columns of gld_markets.daily_close")).toBeInTheDocument();
    expect(screen.getByText("Rename close_usd to close")).toBeInTheDocument();
    expect(screen.getByText("Closes")).toBeInTheDocument();
    expect(screen.getByText(/Written by loader/)).toBeInTheDocument();
    await userEvent.setup().click(screen.getByTestId("app-request-approve-r9"));
    expect(await screen.findByRole("link", { name: "Open the table" })).toHaveAttribute("href", "/data/gld_markets/daily_close?tab=schema");
  });

  it("shows what a request changes on a metric, and where it shows", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_: unknown, init?: RequestInit) =>
        json(init?.method === "POST" ? { ...METRIC, status: "approved", result: { metric: "revenue" } } : [METRIC]),
      ),
    );
    renderIt();
    expect(await screen.findByText("Change metric revenue")).toBeInTheDocument();
    expect(screen.getByTestId("metric-change")).toHaveTextContent(/^Only rows where: nothing → b > 0$/);
    expect(screen.getByText("Changes what these dashboards show: Sales")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByTestId("app-request-approve-r10"));
    expect(await screen.findByRole("link", { name: "See its values" })).toHaveAttribute("href", "/metrics?metric=revenue");
  });

  it("only engineers can approve", async () => {
    role.current = "analyst";
    vi.stubGlobal("fetch", vi.fn(async () => json([RUN])));
    renderIt();
    expect(await screen.findByTestId("app-request-approve-r1")).toBeDisabled();
    expect(screen.getByTestId("app-request-reject-r1")).toBeEnabled();
  });

  it("shows the SQL of a requested model and dashboard, and links to the created dashboard", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) =>
        init?.method === "POST"
          ? json({ ...BOARD, status: "approved", result: { dashboard_id: "d1", name: "Sales" } })
          : json([MODEL, BOARD]),
      ),
    );
    renderIt();
    expect(await screen.findByText("Create SQL model customer_revenue in project sales")).toBeInTheDocument();
    expect(screen.getByText("SELECT customer FROM t")).toBeInTheDocument();
    expect(screen.getByText("Create dashboard “Sales” with 1 widget")).toBeInTheDocument();
    expect(screen.getByText("SELECT 1 AS n")).toBeInTheDocument();
    await userEvent.setup().click(screen.getByTestId("app-request-approve-r6"));
    expect(await screen.findByRole("link", { name: "Open the dashboard" })).toHaveAttribute("href", "/dashboards/d1");
  });
});
