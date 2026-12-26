import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TableDetail } from "../api/types";
import { EnvironmentProvider } from "../lib/environment";
import { ColumnChanges, widerTypes } from "./ColumnChanges";

const role = vi.hoisted(() => ({ value: "engineer" }));
vi.mock("../lib/auth", () => ({
  useUser: () => ({ id: "u1", username: "u", role: role.value }),
  hasRole: (u: { role: string }, min: string) => {
    const order = ["viewer", "analyst", "engineer", "admin"];
    return order.indexOf(u.role) >= order.indexOf(min);
  },
}));

const TABLE = {
  namespace: "gld_m",
  name: "daily",
  schema: [
    { id: 1, name: "symbol", type: "string", required: false, doc: null },
    { id: 2, name: "n", type: "int", required: false, doc: null },
    { id: 3, name: "close", type: "double", required: false, doc: null },
  ],
} as unknown as TableDetail;

const HISTORY = {
  schema_id: 4,
  types: ["string", "long"],
  built_by_model: false,
  earlier: [
    { schema_id: 3, going_back: ["brings back volume"], blocked: null },
    { schema_id: 2, going_back: ["changes n from int to long"], blocked: "n already has long values" },
  ],
};

function setup(history: object = HISTORY) {
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (init?.body) calls.push({ url, body: JSON.parse(String(init.body)) });
      const out = url.includes("/check")
        ? { used_by: [{ kind: "saved_query", name: "Closes", id: "q", columns: ["close"] }], written_by: ["loader"] }
        : init?.method === "POST"
          ? TABLE
          : url.includes("/columns")
            ? history
            : [];
      return new Response(JSON.stringify(out), { status: 200, headers: { "Content-Type": "application/json" } });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <EnvironmentProvider>
          <ColumnChanges t={TABLE} />
        </EnvironmentProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return calls;
}

afterEach(() => {
  vi.unstubAllGlobals();
  role.value = "engineer";
});

describe("ColumnChanges", () => {
  it("shows what a change breaks before it is made", async () => {
    const calls = setup();
    await userEvent.click(await screen.findByTestId("columns-edit"));
    expect(screen.getByTestId("columns-review")).toBeDisabled();
    await userEvent.clear(screen.getByLabelText("Name of close"));
    await userEvent.type(screen.getByLabelText("Name of close"), "price");
    await userEvent.selectOptions(screen.getByLabelText("Type of n"), "long");
    await userEvent.click(screen.getByLabelText("Drop symbol"));
    await userEvent.click(screen.getByText("Add a column"));
    await userEvent.type(screen.getByLabelText("Name of new column"), "volume");
    await userEvent.click(screen.getByTestId("columns-review"));
    const effect = await screen.findByTestId("columns-effect");
    expect(effect).toHaveTextContent("Rename close to price");
    expect(effect).toHaveTextContent("Closes");
    expect(effect).toHaveTextContent("Written by loader");
    await userEvent.click(within(effect).getByText("Change anyway"));
    expect(await screen.findByTestId("columns-edit")).toBeInTheDocument();
    const changes = [
      { op: "drop", name: "symbol" },
      { op: "widen", name: "n", type: "long" },
      { op: "rename", name: "close", to: "price" },
      { op: "add", name: "volume", type: "string" },
    ];
    expect(calls.map((c) => c.body)).toEqual([
      { changes, schema_id: 4 },
      { changes, schema_id: 4, accept_uses: true },
    ]);
  });

  it("asks for a new review after another edit", async () => {
    setup();
    await userEvent.click(await screen.findByTestId("columns-edit"));
    await userEvent.click(screen.getByLabelText("Drop symbol"));
    await userEvent.click(screen.getByTestId("columns-review"));
    await screen.findByTestId("columns-effect");
    await userEvent.click(screen.getByLabelText("Drop close"));
    expect(screen.queryByTestId("columns-effect")).not.toBeInTheDocument();
  });

  it("goes back only where that is possible", async () => {
    const calls = setup();
    const list = await screen.findByTestId("columns-earlier");
    expect(list).toHaveTextContent("Not possible: n already has long values.");
    await userEvent.click(within(list).getByText("Earlier columns (2)"));
    await userEvent.click(within(list).getByText("Go back"));
    expect(calls[0]).toEqual({ url: expect.stringContaining("/columns/restore"), body: { to_schema_id: 3, schema_id: 4 } });
  });

  it("points to the SQL model that builds the table", async () => {
    setup({ ...HISTORY, built_by_model: true });
    expect(await screen.findByText(/A SQL model builds this table/)).toBeInTheDocument();
    expect(screen.queryByTestId("columns-edit")).not.toBeInTheDocument();
  });

  it("is not shown to people who cannot change tables", () => {
    role.value = "analyst";
    setup();
    expect(screen.queryByTestId("column-changes")).not.toBeInTheDocument();
  });

  it("offers only types that keep the values", () => {
    expect(widerTypes("decimal(18, 2)")).toEqual(["decimal(28, 2)", "decimal(38, 2)"]);
    expect(widerTypes("string")).toEqual([]);
  });
});
