import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { FailingPipelines } from "./FailingPipelines";

afterEach(() => vi.unstubAllGlobals());

function show(failing: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(failing), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <FailingPipelines />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const F = {
  pipeline: "daily_orders",
  environment: "prod",
  run_id: "r1",
  error: "silver: boom",
  failed_at: "2026-12-22T05:00:00Z",
  since: "2026-12-20T05:00:00Z",
  failed_runs: 3,
  explanation: "A column is gone.",
};

describe("FailingPipelines", () => {
  it("shows the explanation, or the error with a question for the assistant", async () => {
    show([F, { ...F, pipeline: "daily_customers", environment: "dev", run_id: "r2", failed_runs: 1, explanation: null }]);
    const items = await screen.findAllByTestId("failing-pipeline");
    expect(items[0]).toHaveTextContent("The assistant: A column is gone.");
    expect(items[0]).toHaveTextContent("3 failed runs since");
    expect(items[0]).not.toHaveTextContent("Ask the assistant");
    expect(screen.getByRole("link", { name: "daily_orders" })).toHaveAttribute("href", "/pipelines/runs/r1");
    expect(items[1]).toHaveTextContent("dev");
    expect(items[1]).toHaveTextContent("silver: boom");
    const ask = screen.getByRole("link", { name: "Ask the assistant why" }).getAttribute("href") ?? "";
    expect(decodeURIComponent(ask)).toContain("run r2 of daily_customers");
  });

  it("says so when nothing fails", async () => {
    show([]);
    expect(await screen.findByText("No failing pipelines")).toBeInTheDocument();
  });
});
