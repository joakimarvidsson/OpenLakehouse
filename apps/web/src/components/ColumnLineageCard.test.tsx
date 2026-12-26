import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import type { TableDetail } from "../api/types";
import { ColumnLineageCard } from "./ColumnLineageCard";

afterEach(() => vi.unstubAllGlobals());

it("follows a column both ways", async () => {
  const fetched = vi.fn(async (_: RequestInfo | URL) =>
    new Response(
      JSON.stringify({
        table: "mdl_m.prices",
        column: "eur",
        upstream: [
          { from_table: "gld_m.daily", from_column: "close", to_table: "mdl_m.prices", to_column: "eur", model: "prices", project: "m", expression: "close * 0.9" },
          { from_table: "slv_m.raw", from_column: null, to_table: "gld_m.daily", to_column: "close", pipeline: "loader" },
        ],
        downstream: [],
        unread_models: ["m/odd"],
      }),
      { status: 200, headers: { "Content-Type": "application/json" } },
    ),
  );
  vi.stubGlobal("fetch", fetched);
  const t = { namespace: "mdl_m", name: "prices", schema: [{ id: 1, name: "eur", type: "double" }] } as unknown as TableDetail;
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ColumnLineageCard t={t} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(fetched).not.toHaveBeenCalled();
  await userEvent.selectOptions(screen.getByLabelText("Column"), "eur");
  expect(await screen.findByRole("link", { name: "gld_m.daily.close" })).toHaveAttribute("href", "/data/gld_m/daily?tab=lineage");
  expect(screen.getByText("close * 0.9")).toBeInTheDocument();
  expect(screen.getByText(/by pipeline loader, columns not known/)).toBeInTheDocument();
  expect(screen.getByText("No SQL model computes a column from it.")).toBeInTheDocument();
  expect(screen.getByText(/Not read: m\/odd/)).toBeInTheDocument();
  expect(String(fetched.mock.calls[0]![0])).toContain("/catalog/tables/mdl_m/prices/column-lineage?column=eur");
});
