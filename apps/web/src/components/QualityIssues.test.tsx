import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { QualityIssues } from "./QualityIssues";

afterEach(() => vi.unstubAllGlobals());

function show(issues: unknown) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify(issues), { status: 200, headers: { "Content-Type": "application/json" } })),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <QualityIssues />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const ISSUE = {
  namespace: "gld_sales",
  table: "dim_customers",
  check: "not_null(country)",
  status: "failed",
  observed: "7",
  expected: "0",
  at: "2026-12-18T05:00:00Z",
  since: "2026-12-15T05:00:00Z",
  run_id: "r1",
  pipeline: "daily_customers",
};

describe("QualityIssues", () => {
  it("lists failing checks with a link to the table and a question for the assistant", async () => {
    show([ISSUE, ...Array.from({ length: 9 }, (_, i) => ({ ...ISSUE, check: `c${i}`, status: "warning" }))]);
    expect(await screen.findAllByTestId("quality-issue")).toHaveLength(8);
    expect(screen.getByText(/not_null\(country\): 7 \(expected 0\)/)).toBeInTheDocument();
    expect(screen.getAllByRole("link", { name: "gld_sales.dim_customers" })[0]).toHaveAttribute("href", "/data/gld_sales/dim_customers");
    const ask = screen.getAllByTestId("quality-explain")[0]?.getAttribute("href") ?? "";
    expect(decodeURIComponent(ask)).toContain("not_null(country) on gld_sales.dim_customers");
    expect(screen.getByText("and 2 more")).toBeInTheDocument();
  });

  it("says so when every check passes", async () => {
    show([]);
    expect(await screen.findByText("No failing checks")).toBeInTheDocument();
  });
});
