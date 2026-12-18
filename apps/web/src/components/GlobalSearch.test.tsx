import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EnvironmentProvider } from "../lib/environment";
import { GlobalSearch } from "./Shell";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function renderSearch() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <EnvironmentProvider>
          <GlobalSearch />
        </EnvironmentProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("GlobalSearch", () => {
  it("adds tables related by meaning after the name matches, without repeating them", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.startsWith("/api/catalog/search")) return json([{ kind: "table", namespace: "gld_sales", table: "fct_orders" }]);
        if (url.startsWith("/api/catalog/semantic-search"))
          return json([
            { namespace: "gld_sales", table: "fct_orders", comment: "", score: 0.9 },
            { namespace: "gld_sales", table: "dim_customer", comment: "One row per customer", score: 0.7 },
          ]);
        return json([]);
      }),
    );
    renderSearch();
    await userEvent.type(screen.getByTestId("global-search"), "customer spend");
    const related = await screen.findAllByTestId("search-related");
    expect(related).toHaveLength(1);
    expect(related[0]).toHaveTextContent("gld_sales.dim_customer");
    expect(related[0]).toHaveTextContent("One row per customer");
  });

  it("still shows name matches when semantic search is not configured", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        if (url.startsWith("/api/catalog/search")) return json([{ kind: "table", namespace: "gld_sales", table: "fct_orders" }]);
        if (url.startsWith("/api/catalog/semantic-search")) return json({ detail: "needs a local model" }, 503);
        return json([]);
      }),
    );
    renderSearch();
    await userEvent.type(screen.getByTestId("global-search"), "orders");
    expect(await screen.findByText("gld_sales.fct_orders")).toBeInTheDocument();
    expect(screen.queryByTestId("search-related")).not.toBeInTheDocument();
    expect(screen.queryByText(/needs a local model/)).not.toBeInTheDocument();
  });
});
