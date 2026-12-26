import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import { EnvironmentProvider } from "../lib/environment";
import { RowSearch } from "./RowSearch";

afterEach(() => vi.unstubAllGlobals());

function setup(answer: () => Response) {
  const fetch = vi.fn(async (url: string) => (url.includes("/search") ? answer() : new Response("[]")));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <EnvironmentProvider>
        <RowSearch ns="slv_shop" table="reviews" />
      </EnvironmentProvider>
    </QueryClientProvider>,
  );
  return { fetch, user: userEvent.setup() };
}

it("shows the closest rows with their score", async () => {
  const found = { table: "slv_shop.reviews", key: "id", columns: ["id", "review", "score"], rows: [[1, "The pen leaks", 0.61]] };
  const { fetch, user } = setup(() => new Response(JSON.stringify(found)));
  expect(screen.getByTestId("row-search-go")).toBeDisabled();
  await user.type(screen.getByTestId("row-search-input"), "broken pens{Enter}");
  expect(await screen.findByTestId("row-search-result")).toHaveTextContent("The pen leaks");
  expect(fetch.mock.calls.map(([u]) => u).filter((u) => u.includes("/search"))).toEqual(["/api/catalog/tables/slv_shop/reviews/search?q=broken+pens"]);
  await user.click(screen.getByRole("button", { name: "Clear" }));
  expect(screen.queryByTestId("row-search-result")).not.toBeInTheDocument();
});

it("says how to make a table searchable", async () => {
  const { user } = setup(() => new Response(JSON.stringify({ detail: "slv_shop.reviews cannot be searched by meaning yet." }), { status: 409 }));
  await user.type(screen.getByTestId("row-search-input"), "broken pens{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent("cannot be searched by meaning yet");
});
