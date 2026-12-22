import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TableUse } from "../api/types";
import { TableUses } from "./TableUses";

function show(used_by: TableUse[]) {
  const fetch = vi.fn(
    async (_url: string) =>
      new Response(JSON.stringify({ table: "gld_sales.fct_orders", exists: true, used_by }), {
        headers: { "Content-Type": "application/json" },
      }),
  );
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <TableUses ns="gld_sales" table="fct_orders" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetch;
}

afterEach(() => vi.unstubAllGlobals());

describe("TableUses", () => {
  it("lists what reads the table, the columns it uses and where to open it", async () => {
    const fetch = show([
      { kind: "model", name: "stg_orders", project: "sales", table: "mdl_sales.stg_orders", columns: ["customer"] },
      { kind: "dashboard", name: "Overview", id: "d 1", widget: "Orders", columns: [] },
      { kind: "saved_query", name: "Everything", id: "q1", columns: null },
      { kind: "pipeline", name: "features", table: "gld_sales.features", columns: null },
    ]);
    const items = await screen.findAllByTestId("table-use");
    expect(items.map((i) => i.textContent)).toEqual([
      "stg_ordersSQL model in sales: customer",
      "OverviewDashboard, widget Orders: only counts rows",
      "EverythingSaved query: may use every column",
      "featuresPipeline that writes gld_sales.features",
    ]);
    expect(screen.getByRole("link", { name: "Overview" })).toHaveAttribute("href", "/dashboards/d%201");
    expect(String(fetch.mock.calls[0]![0])).toBe("/api/catalog/tables/gld_sales/fct_orders/usage");
  });

  it("says so when nothing reads the table", async () => {
    show([]);
    expect(await screen.findByText("Nothing reads this table")).toBeInTheDocument();
  });
});
