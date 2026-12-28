import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import AgentPage from "./Agent";

const role = { current: "engineer" };
vi.mock("../lib/auth", () => ({
  useUser: () => ({ username: "eng", role: role.current }),
  hasRole: (u: { role: string }, min: string) =>
    ["viewer", "analyst", "engineer", "admin"].indexOf(u.role) >= ["viewer", "analyst", "engineer", "admin"].indexOf(min),
}));

afterEach(() => {
  vi.unstubAllGlobals();
  role.current = "engineer";
});

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const ALERT = {
  metric: "visits",
  measure: "change_pct",
  period: "month",
  op: "below",
  threshold: -20,
  filters: [],
  cron: "0 7 * * *",
  timezone: "Europe/Oslo",
};
const STATUS = { configured: true, model: "bonsai-2:9b", endpoint_host: "ollama", executes_sql: false, sends: "your question", agent_sends: "the conversation, with rows" };
const TURN = {
  answer: "ann has the highest total, 14.5.",
  steps: [
    { tool: "search_catalog", arguments: { query: "orders" }, ok: true },
    { tool: "run_sql", arguments: { sql: "SELECT 1" }, ok: true },
  ],
  proposals: [
    { kind: "query", title: "Totals per customer", sql: "SELECT customer, sum(amount) FROM lakehouse.gld_sales.fct_orders GROUP BY 1" },
    { kind: "pipeline_run", pipeline: "sales_medallion", params: { days: 3 }, reason: "Orders are a day old" },
  ],
  model: "bonsai-2:9b",
  provider: "local",
  executes: false,
};

function sse(...events: [string, unknown][]) {
  const text = events.map(([e, d]) => `event: ${e}\ndata: ${JSON.stringify(d)}\n\n`).join("");
  return new Response(text, { status: 200, headers: { "Content-Type": "text/event-stream" } });
}

function renderPage(path: string | { pathname: string; state: unknown } = "/assistant") {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[path]}>
        <AgentPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Assistant (workspace agent)", () => {
  it("offers questions that the loaded data answers, and asks one with a click", async () => {
    const sources = [
      { pipeline: "debt_medallion", state: "loaded", example: "How much did the debt grow?" },
      { pipeline: "weather_medallion", state: "not_loaded", example: "Where did it rain?" },
      { pipeline: "own_medallion", state: "loaded", example: null },
    ];
    const asked: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/agent/stream") {
          asked.push(JSON.parse(String(init?.body)).messages);
          return sse(["turn", TURN]);
        }
        return url === "/api/assistant/status" ? json(STATUS) : json(url === "/api/pipelines/sources" ? sources : []);
      }),
    );
    renderPage();
    const idea = await screen.findByRole("button", { name: "How much did the debt grow?" });
    expect(screen.queryByRole("button", { name: "Where did it rain?" })).toBeNull();
    await userEvent.click(idea);
    await waitFor(() => expect(screen.getByTestId("agent-assistant")).toBeInTheDocument());
    expect(asked).toEqual([[{ role: "user", content: "How much did the debt grow?" }]]);
    expect(screen.queryByTestId("agent-ideas")).toBeNull(); // the conversation has begun
  });

  it("opens the conversation that a link names", async () => {
    const saved = { id: "c9", title: "t", messages: [{ role: "assistant", content: "Two checks fail." }] };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/assistant/status" ? json(STATUS) : url === "/api/assistant/conversations/c9" ? json(saved) : json([]),
      ),
    );
    renderPage("/assistant?conversation=c9");
    expect(await screen.findByText("Two checks fail.")).toBeInTheDocument();
  });

  it("sends the conversation, shows the answer, tools and proposals, and starts a run only on approval", async () => {
    const bodies: unknown[] = [];
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push(url);
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/conversations") return json([]);
        if (url === "/api/assistant/agent/stream") {
          bodies.push(JSON.parse(String(init?.body)));
          return sse(["step", TURN.steps[0]], ["step", TURN.steps[1]], ["turn", { ...TURN, conversation_id: "c1" }]);
        }
        if (url === "/api/pipelines/sales_medallion/runs") return json({ id: "run-1", status: "queued" }, 202);
        return json({ detail: "unexpected" }, 500);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "Who spends the most?");
    await user.click(screen.getByTestId("agent-send"));

    expect(screen.getByTestId("agent-sends")).toHaveTextContent("Sends the conversation, with rows, to bonsai-2:9b (ollama).");
    expect(await screen.findByText("ann has the highest total, 14.5.")).toBeInTheDocument();
    expect(bodies[0]).toEqual({ messages: [{ role: "user", content: "Who spends the most?" }], conversation_id: null });
    expect(screen.getByTestId("agent-steps")).toHaveTextContent("Used 2 tools");
    expect(screen.getByTestId("agent-open-sql")).toHaveAttribute(
      "href",
      `/sql?sql=${encodeURIComponent(TURN.proposals[0]!.sql as string)}`,
    );
    // Nothing ran on its own: the pipeline starts only when the user approves.
    expect(calls).not.toContain("/api/pipelines/sales_medallion/runs");
    await user.click(screen.getByTestId("agent-approve-run"));
    expect(await screen.findByTestId("agent-run-link")).toHaveAttribute("href", "/pipelines/runs/run-1");

    // The next turn carries the visible history and continues the saved conversation.
    await user.type(screen.getByTestId("agent-input"), "And the second?");
    await user.click(screen.getByTestId("agent-send"));
    await screen.findAllByText("ann has the highest total, 14.5.");
    expect((bodies[1] as { messages: unknown[] }).messages).toEqual([
      { role: "user", content: "Who spends the most?" },
      { role: "assistant", content: "ann has the highest total, 14.5." },
      { role: "user", content: "And the second?" },
    ]);
    expect((bodies[1] as { conversation_id: string }).conversation_id).toBe("c1");
  });

  it("does not let an analyst approve a pipeline run and names a cloud provider that answered", async () => {
    role.current = "analyst";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/assistant/status"
          ? json(STATUS)
          : url === "/api/assistant/conversations"
            ? json([])
            : sse(["turn", { ...TURN, model: "glm-5.3:free", provider: "openrouter" }]),
      ),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "hi");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByTestId("agent-approve-run")).toBeDisabled();
    expect(screen.getByText("glm-5.3:free via openrouter")).toBeInTheDocument();
  });

  it("opens a saved conversation with its tools and proposals, and deletes it", async () => {
    const calls: string[] = [];
    let saved = [{ id: "c9", title: "Who spends the most?", updated_at: "2026-12-18T10:00:00Z", messages: 2 }];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push(`${init?.method ?? "GET"} ${url}`);
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/conversations") return json(saved);
        if (url === "/api/assistant/conversations/c9" && init?.method === "DELETE") {
          saved = [];
          return new Response(null, { status: 204 });
        }
        if (url === "/api/assistant/conversations/c9")
          return json({
            id: "c9",
            title: "Who spends the most?",
            created_at: "2026-12-18T10:00:00Z",
            updated_at: "2026-12-18T10:00:00Z",
            messages: [
              { role: "user", content: "Who spends the most?" },
              { role: "assistant", content: TURN.answer, steps: TURN.steps, proposals: TURN.proposals, model: "bonsai-2:9b", provider: "local" },
            ],
          });
        return json({ detail: "unexpected" }, 500);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByTestId("agent-conversation"));
    expect(await screen.findByText(TURN.answer)).toBeInTheDocument();
    expect(screen.getByTestId("agent-steps")).toHaveTextContent("Used 2 tools");
    expect(screen.getAllByTestId("agent-proposal")).toHaveLength(2);
    await user.click(screen.getByTestId("agent-conversation-delete"));
    expect(await screen.findByText(/visible only to you/)).toBeInTheDocument();
    expect(calls).toContain("DELETE /api/assistant/conversations/c9");
    expect(screen.queryByText(TURN.answer)).not.toBeInTheDocument();
  });

  it("saves a proposed note only when the user confirms, then lists and forgets it", async () => {
    let memories: { id: string; note: string; created_at: string }[] = [];
    const posts: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/conversations") return json([]);
        if (url === "/api/assistant/agent/stream")
          return sse(["turn", { ...TURN, steps: [], proposals: [{ kind: "memory", note: "Report amounts in EUR" }] }]);
        if (url === "/api/assistant/memories" && init?.method === "POST") {
          posts.push(JSON.parse(String(init.body)));
          memories = [{ id: "m1", note: "Report amounts in EUR", created_at: "2026-12-18T10:00:00Z" }];
          return json(memories[0], 201);
        }
        if (url === "/api/assistant/memories/m1" && init?.method === "DELETE") {
          memories = [];
          return new Response(null, { status: 204 });
        }
        if (url === "/api/assistant/memories") return json(memories);
        return json([]);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "Always use EUR");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByText("Report amounts in EUR")).toBeInTheDocument();
    expect(posts).toEqual([]); // nothing saved until confirmed
    await user.click(screen.getByTestId("agent-save-memory"));
    expect(await screen.findByTestId("agent-memory-saved")).toBeInTheDocument();
    expect(posts).toEqual([{ note: "Report amounts in EUR" }]);
    expect(await screen.findByTestId("agent-memories")).toHaveTextContent("remembers 1 note");
    await user.click(screen.getByTestId("agent-forget-m1"));
    await waitFor(() => expect(screen.queryByTestId("agent-memories")).not.toBeInTheDocument());
  });

  it("creates a drafted SQL model only when the engineer confirms it", async () => {
    const posts: { url: string; body: unknown }[] = [];
    const model = { kind: "model", project: "sales", name: "customer_revenue", sql: "SELECT 1", description: "Revenue" };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/conversations") return json([]);
        if (url === "/api/assistant/agent/stream") return sse(["turn", { ...TURN, steps: [], proposals: [model] }]);
        if (url === "/api/projects/sales/models" && init?.method === "POST") {
          posts.push({ url, body: JSON.parse(String(init.body)) });
          return json({ name: "customer_revenue" }, 201);
        }
        if (url === "/api/projects/sales/models/build") {
          posts.push({ url, body: JSON.parse(String(init?.body)) });
          return json({ id: "run1" }, 202);
        }
        return json([]);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "Draft revenue per customer");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByText("New SQL model customer_revenue in sales")).toBeInTheDocument();
    expect(posts).toEqual([]);
    await user.click(screen.getByTestId("agent-create-model"));
    expect(await screen.findByTestId("agent-model-created")).toBeInTheDocument();
    expect(posts).toEqual([
      { url: "/api/projects/sales/models", body: { name: "customer_revenue", sql: "SELECT 1", description: "Revenue" } },
    ]);
    await user.click(screen.getByTestId("build-now"));
    expect(await screen.findByTestId("build-now-run")).toHaveAttribute("href", "/pipelines/runs/run1");
    expect(posts[1]).toEqual({ url: "/api/projects/sales/models/build", body: { select: "+customer_revenue" } });
  });

  it("shows a proposed model change as a diff and applies it only on the SQL it was drafted from", async () => {
    const puts: unknown[] = [];
    const edit = {
      kind: "model_edit",
      project: "sales",
      name: "stg_orders",
      base_sql: "SELECT id, customer\nFROM t",
      sql: "SELECT id\nFROM t",
      summary: "Drop customer",
      removed_columns: ["customer"],
      broken_tests: [{ type: "not_null", column: "customer" }],
      used_by: [{ kind: "dashboard", name: "Overview", id: "d1", widget: "Top", columns: ["customer"] }],
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/conversations") return json([]);
        if (url === "/api/assistant/agent/stream") return sse(["turn", { ...TURN, steps: [], proposals: [edit] }]);
        if (url === "/api/projects/sales/models/stg_orders" && init?.method === "PUT") {
          puts.push(JSON.parse(String(init.body)));
          return puts.length === 1 ? json({ detail: "Model stg_orders was changed" }, 409) : json({ name: "stg_orders" });
        }
        return json([]);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "Drop customer");
    await user.click(screen.getByTestId("agent-send"));
    const lines = Array.from((await screen.findByTestId("agent-model-diff")).children).map((c) => c.textContent);
    expect(lines).toEqual(["- SELECT id, customer", "+ SELECT id", "  FROM t"]);
    expect(screen.getByTestId("agent-model-breaks")).toHaveTextContent("removes customer from the table. 1 data test will fail");
    expect(screen.getByTestId("agent-model-used-by")).toHaveTextContent("OverviewDashboard, widget Top: customer");
    expect(puts).toEqual([]);
    await user.click(screen.getByTestId("agent-apply-model"));
    expect(await screen.findByText("Model stg_orders was changed")).toBeInTheDocument();
    await user.click(screen.getByTestId("agent-apply-model"));
    expect(await screen.findByTestId("agent-model-applied")).toBeInTheDocument();
    expect(puts[0]).toEqual({ sql: edit.sql, expected_sql: edit.base_sql });
  });

  it("adds a drafted widget and changes an existing one only when confirmed", async () => {
    role.current = "analyst";
    const sent: { method: string; url: string; body: unknown }[] = [];
    const chart = { type: "kpi", y: ["n"], aggregation: "none" };
    const board = { kind: "widget", dashboard_id: "d1", dashboard: "Sales" };
    const position = { x: 0, y: 4, w: 3, h: 2 };
    const add = { ...board, widget_id: null, title: "Total", sql: "SELECT 1 AS n", chart, position, base: null };
    const line = { type: "line", x: "day", y: ["n"], aggregation: "none" };
    const base = { title: "Orders", sql: "SELECT 2", chart: { ...line, type: "bar" }, updated_at: "2026-12-22T10:00:00+00:00" };
    const change = { ...board, widget_id: "w1", title: "Orders", sql: "SELECT 2", chart: line, position: null, base };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/conversations") return json([]);
        if (url === "/api/assistant/agent/stream") return sse(["turn", { ...TURN, steps: [], proposals: [add, change] }]);
        if (url.startsWith("/api/dashboards/d1/widgets")) {
          sent.push({ method: String(init?.method), url, body: JSON.parse(String(init?.body)) });
          return json({ id: "d1" });
        }
        return json([]);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "Improve Sales");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByText("Add a widget to Sales")).toBeInTheDocument();
    expect(screen.getByText("Change widget “Orders” on Sales")).toBeInTheDocument();
    expect(screen.getByText("Orders: bar of n by day → Orders: line of n by day")).toBeInTheDocument();
    expect(sent).toEqual([]);
    for (const b of screen.getAllByTestId("agent-apply-widget")) await user.click(b);
    expect(await screen.findAllByTestId("agent-widget-link")).toHaveLength(2);
    expect(sent).toEqual([
      { method: "POST", url: "/api/dashboards/d1/widgets", body: { title: "Total", sql: "SELECT 1 AS n", chart, position } },
      {
        method: "PATCH",
        url: "/api/dashboards/d1/widgets/w1",
        body: { title: "Orders", sql: "SELECT 2", chart: line, expected_updated_at: base.updated_at },
      },
    ]);
  });

  it("creates a drafted dashboard with its widgets only when an analyst confirms it", async () => {
    role.current = "analyst";
    const posts: unknown[] = [];
    const widgets = [
      { title: "Total", sql: "SELECT 1 AS n", chart: { type: "kpi", y: ["n"] }, position: { x: 0, y: 0, w: 3, h: 2 } },
    ];
    const proposal = { kind: "dashboard", name: "Sales", description: "Orders overview", widgets };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/conversations") return json([]);
        if (url === "/api/assistant/agent/stream") return sse(["turn", { ...TURN, steps: [], proposals: [proposal] }]);
        if (url === "/api/dashboards" && init?.method === "POST") {
          posts.push(JSON.parse(String(init.body)));
          return json({ id: "d1", name: "Sales" }, 201);
        }
        return json([]);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "Draft a sales dashboard");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByText("New dashboard: Sales")).toBeInTheDocument();
    expect(screen.getByText("Total (kpi)")).toBeInTheDocument();
    expect(posts).toEqual([]);
    await user.click(screen.getByTestId("agent-create-dashboard"));
    expect(await screen.findByTestId("agent-dashboard-link")).toHaveAttribute("href", "/dashboards/d1");
    expect(posts).toEqual([{ name: "Sales", description: "Orders overview", widgets }]);
  });

  it.each([
    {
      proposal: {
        kind: "notebook",
        project: "sales",
        name: "new-orders",
        title: "New orders",
        steps: [{ title: "Orders", text: "How many there are.", sql: "SELECT 1 AS n", chart: { type: "kpi", y: ["n"] } }],
        source: "import marimo",
      },
      shown: "Orders (kpi)",
      button: "Create notebook",
      request: ["POST", "/api/notebooks/sales"],
      body: { name: "new-orders", source: "import marimo" },
    },
    {
      proposal: {
        kind: "schedule",
        name: "Daily orders",
        pipeline: "daily_orders",
        cron: "0 6 * * *",
        timezone: "UTC",
        params: {},
        next_run_at: "2026-12-23T06:00:00+00:00",
      },
      shown: "Schedule pipeline daily_orders",
      button: "Create schedule",
      request: ["POST", "/api/schedules"],
      body: { name: "Daily orders", pipeline: "daily_orders", cron: "0 6 * * *", timezone: "UTC", params: {} },
    },
    {
      proposal: {
        kind: "schedule",
        name: "Load stores",
        pipeline: "ingest_file",
        cron: "",
        timezone: "UTC",
        params: { target_table: "stores" },
        next_run_at: null,
        watch_path: "landing/shops/*.csv",
      },
      shown: "Load each new file",
      button: "Create schedule",
      request: ["POST", "/api/schedules"],
      body: { name: "Load stores", pipeline: "ingest_file", watch_path: "landing/shops/*.csv", params: { target_table: "stores" } },
    },
    {
      proposal: {
        kind: "model_tests",
        project: "sales",
        model: "stg_orders",
        tests: [{ type: "unique", column: "order_id" }, { type: "min_rows", min_rows: 1 }],
      },
      shown: "unique(order_id)",
      button: "Add 2 tests",
      request: ["PUT", "/api/projects/sales/models/stg_orders"],
      body: { add_tests: [{ type: "unique", column: "order_id" }, { type: "min_rows", min_rows: 1 }] },
    },
    {
      proposal: {
        kind: "table_docs",
        namespace: "gld_sales",
        table: "fct_orders",
        comment: null,
        columns: { amount: "Order value in EUR" },
        base: { amount: "Old text" },
      },
      shown: "Replaces: Old text",
      button: "Save descriptions",
      request: ["PUT", "/api/catalog/tables/gld_sales/fct_orders/docs"],
      body: { columns: { amount: "Order value in EUR" }, expected: { amount: "Old text" } },
    },
    {
      proposal: {
        kind: "metric",
        metric: { name: "aov", table: "gld_sales.fct_orders", expression: "AVG(amount)" },
        before: null,
        dashboards: [],
      },
      shown: "AVG(amount)",
      button: "Create metric",
      request: ["POST", "/api/metric-definitions"],
      body: { name: "aov", table: "gld_sales.fct_orders", expression: "AVG(amount)" },
    },
    {
      proposal: { kind: "metric_alert", alert: ALERT, value: 125, compared: -30.55, reached: true },
      shown: "When visits of the last month fell by more than 20% from the month before. Checked Every day at 07:00 (Europe/Oslo).",
      button: "Set alert",
      request: ["POST", "/api/metric-alerts"],
      body: ALERT,
    },
    {
      proposal: { kind: "question_schedule", question: "Failing checks?", cron: "0 7 * * 1-5", timezone: "Europe/Oslo" },
      shown: "“Failing checks?”, Monday to Friday at 07:00 (Europe/Oslo)",
      button: "Schedule question",
      request: ["POST", "/api/assistant/tasks"],
      body: { question: "Failing checks?", cron: "0 7 * * 1-5", timezone: "Europe/Oslo" },
    },
  ])("carries out a $proposal.kind proposal only on the click", async ({ proposal, shown, button, request, body }) => {
    const writes: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/agent/stream") return sse(["turn", { ...TURN, steps: [], proposals: [proposal] }]);
        if (init?.method && init.method !== "GET") {
          writes.push([init.method, url.split("?")[0], JSON.parse(String(init.body))]);
          return writes.length === 1 ? json({ detail: "changed since this draft" }, 409) : json({});
        }
        return json([]);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "please");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByText(shown)).toBeInTheDocument();
    expect(writes).toEqual([]);
    await user.click(screen.getByRole("button", { name: button }));
    expect(await screen.findByText(/changed since this draft/)).toBeInTheDocument();
    expect(screen.queryByTestId("agent-confirmed")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: button }));
    expect(await screen.findByTestId("agent-confirmed")).toBeInTheDocument();
    expect(writes).toEqual([[...request, body], [...request, body]]);
  });

  it.each([
    [true, 1],
    [false, 0],
  ])("warms the model on opening only when it is local (%s)", async (isLocal, times) => {
    const providers = [{ name: "x", host: "h", model: "m", local: isLocal }];
    const f = vi.fn(async (url: string) =>
      url === "/api/assistant/status"
        ? json({ ...STATUS, providers })
        : url === "/api/assistant/agent/warm"
          ? json({ detail: "down" }, 500) // a failure is not shown
          : json([]),
    );
    vi.stubGlobal("fetch", f);
    renderPage();
    await screen.findByTestId("agent-input");
    await waitFor(() => expect(f.mock.calls.filter(([u]) => u === "/api/assistant/agent/warm")).toHaveLength(times));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("warns about numbers the assistant did not look up", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/assistant/status"
          ? json(STATUS)
          : url === "/api/assistant/agent/stream"
            ? sse(["turn", { ...TURN, answer: "bob: 20.0", steps: [], proposals: [], unverified: ["20.0"] }])
            : json([]),
      ),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "and bob?");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByTestId("agent-unverified")).toHaveTextContent("Check before you use: 20.0.");
  });

  it("shows a failed turn reported by the stream", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/assistant/status"
          ? json(STATUS)
          : url === "/api/assistant/conversations"
            ? json([])
            : sse(["step", TURN.steps[0]], ["error", { status: 502, detail: "No model answered" }]),
      ),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "hi");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByText("No model answered")).toBeInTheDocument();
  });

  it("prefills the question from a link elsewhere in the product", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => (url === "/api/assistant/status" ? json(STATUS) : json([]))),
    );
    renderPage(`/assistant?q=${encodeURIComponent("Why did run r1 fail?")}`);
    expect(await screen.findByTestId("agent-input")).toHaveValue("Why did run r1 fail?");
  });

  it("sends a question that was typed on the home page, once", async () => {
    const bodies: { messages: unknown }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url === "/api/assistant/status") return json(STATUS);
        if (url !== "/api/assistant/agent/stream") return json([]);
        bodies.push(JSON.parse(String(init?.body)));
        return sse(["turn", { ...TURN, conversation_id: "c1" }]);
      }),
    );
    renderPage({ pathname: "/assistant", state: { ask: "Who spends the most?" } });
    expect(await screen.findByText("ann has the highest total, 14.5.")).toBeInTheDocument();
    expect(bodies.map((b) => b.messages)).toEqual([[{ role: "user", content: "Who spends the most?" }]]);
    expect(screen.getByTestId("agent-input")).toHaveValue("");
  });

  it("uploads files for an engineer and asks to load them", async () => {
    const folders: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (url.includes("/assistant/status")) return json(STATUS);
        if (url.includes("/files/landing") && init?.method === "POST") {
          const body = init.body as FormData;
          folders.push(String(body.get("folder")));
          return json({ path: `landing/${body.get("folder")}/${(body.get("file") as File).name}`, size: 3 }, 201);
        }
        return json([]);
      }),
    );
    const user = userEvent.setup();
    renderPage();
    await user.type(await screen.findByTestId("agent-input"), "New data.");
    await user.upload(screen.getByTestId("agent-files"), [new File(["a"], "a.csv"), new File(["b"], "b.csv")]);
    await waitFor(() => expect(screen.getByTestId("agent-input")).toHaveValue(`New data.\nLoad the files in landing/${folders[0]} into a table: a.csv, b.csv`));
    expect(folders).toHaveLength(2);
    expect(folders[0]).toBe(folders[1]);
    cleanup();

    role.current = "analyst";
    renderPage();
    await screen.findByTestId("agent-input");
    expect(screen.queryByTestId("agent-files")).toBeNull();
  });

  it("explains how to enable it when no model is configured", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ ...STATUS, configured: false })));
    renderPage();
    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument();
  });
});
