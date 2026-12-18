import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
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

const STATUS = { configured: true, model: "bonsai-2:9b", endpoint_host: "ollama", executes_sql: false, sends: "your question" };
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

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <AgentPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("Assistant (workspace agent)", () => {
  it("sends the conversation, shows the answer, tools and proposals, and starts a run only on approval", async () => {
    const bodies: unknown[] = [];
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push(url);
        if (url === "/api/assistant/status") return json(STATUS);
        if (url === "/api/assistant/agent") {
          bodies.push(JSON.parse(String(init?.body)));
          return json(TURN);
        }
        if (url === "/api/pipelines/sales_medallion/runs") return json({ id: "run-1", status: "queued" }, 202);
        return json({ detail: "unexpected" }, 500);
      }),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "Who spends the most?");
    await user.click(screen.getByTestId("agent-send"));

    expect(await screen.findByText("ann has the highest total, 14.5.")).toBeInTheDocument();
    expect(bodies[0]).toEqual({ messages: [{ role: "user", content: "Who spends the most?" }] });
    expect(screen.getByTestId("agent-steps")).toHaveTextContent("Used 2 tools");
    expect(screen.getByTestId("agent-open-sql")).toHaveAttribute(
      "href",
      `/sql?sql=${encodeURIComponent(TURN.proposals[0]!.sql as string)}`,
    );
    // Nothing ran on its own: the pipeline starts only when the user approves.
    expect(calls).not.toContain("/api/pipelines/sales_medallion/runs");
    await user.click(screen.getByTestId("agent-approve-run"));
    expect(await screen.findByTestId("agent-run-link")).toHaveAttribute("href", "/pipelines/runs/run-1");

    // The next turn carries the visible history.
    await user.type(screen.getByTestId("agent-input"), "And the second?");
    await user.click(screen.getByTestId("agent-send"));
    await screen.findAllByText("ann has the highest total, 14.5.");
    expect((bodies[1] as { messages: unknown[] }).messages).toEqual([
      { role: "user", content: "Who spends the most?" },
      { role: "assistant", content: "ann has the highest total, 14.5." },
      { role: "user", content: "And the second?" },
    ]);
  });

  it("does not let an analyst approve a pipeline run and names a cloud provider that answered", async () => {
    role.current = "analyst";
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/assistant/status" ? json(STATUS) : json({ ...TURN, model: "glm-5.3:free", provider: "openrouter" }),
      ),
    );
    renderPage();
    const user = userEvent.setup();
    await user.type(await screen.findByTestId("agent-input"), "hi");
    await user.click(screen.getByTestId("agent-send"));
    expect(await screen.findByTestId("agent-approve-run")).toBeDisabled();
    expect(screen.getByText("glm-5.3:free via openrouter")).toBeInTheDocument();
  });

  it("explains how to enable it when no model is configured", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ ...STATUS, configured: false })));
    renderPage();
    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument();
  });
});
