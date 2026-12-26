import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TableJoin } from "../api/types";
import { TableJoins } from "./TableJoins";

function show(joins: TableJoin[]) {
  const fetch = vi.fn(async (_url: string) => new Response(JSON.stringify(joins), { headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <TableJoins ns="gld_agriculture" table="dim_country" env="prod" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetch;
}

afterEach(() => vi.unstubAllGlobals());

describe("TableJoins", () => {
  it("names the tables and the columns, and opens a query with both", async () => {
    const fetch = show([
      { column: "iso3", table: "gld_countries.dim_country", table_column: "country_code", matches: "one" },
      { column: "country_code", table: "gld_agriculture.fct_product_country_year", table_column: "country_code", matches: "many" },
    ]);
    const items = await screen.findAllByTestId("table-join");
    expect(items.map((i) => i.textContent)).toEqual([
      "gld_countries.dim_countryiso3 = country_codeQuery both",
      "gld_agriculture.fct_product_country_yearcountry_code = country_codeQuery both",
    ]);
    expect(screen.getByRole("link", { name: "gld_countries.dim_country" })).toHaveAttribute("href", "/data/gld_countries/dim_country");
    const query = screen.getByRole("link", { name: "Query with gld_countries.dim_country" }).getAttribute("href")!;
    expect(new URLSearchParams(query.split("?")[1]).get("sql")).toBe(
      "SELECT *\nFROM lakehouse.gld_agriculture.dim_country AS a\nJOIN lakehouse.gld_countries.dim_country AS b ON a.iso3 = b.country_code\nLIMIT 100",
    );
    expect(String(fetch.mock.calls[0]![0])).toMatch(/^\/api\/catalog\/tables\/gld_agriculture\/dim_country\/joins/);
  });

  it("shows nothing for a table that joins to no other", async () => {
    const fetch = show([]);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    await waitFor(() => expect(screen.queryByTestId("table-joins")).toBeNull());
  });
});
