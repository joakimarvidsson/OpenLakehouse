import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RestrictedSchemas } from "./RestrictedSchemas";

afterEach(() => vi.unstubAllGlobals());

const row = (name: string, enforced = true) => ({ name, reason: "Salaries", created_by: "root", created_at: "2026-12-25T10:00:00Z", enforced });

function show(canEdit: boolean, start: ReturnType<typeof row>[]) {
  let rows = start;
  const calls: [string, string, unknown][] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      if (method !== "GET") calls.push([method, url, init?.body ? JSON.parse(String(init.body)) : null]);
      if (method === "PUT") rows = [...rows, row("gld_hr", false)];
      if (method === "DELETE") rows = [];
      const body = url.includes("/catalog/namespaces") ? [{ name: "gld_hr", layer: "gold", properties: {}, restricted: false }] : rows;
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <RestrictedSchemas canEdit={canEdit} />
    </QueryClientProvider>,
  );
  return calls;
}

describe("Restricted schemas", () => {
  it("lets an admin restrict a schema and says when it is not in force yet", async () => {
    const calls = show(true, []);
    expect(await screen.findByText("No restricted schemas")).toBeInTheDocument();
    await userEvent.type(screen.getByTestId("restrict-name"), "gld_hr");
    await userEvent.type(screen.getByTestId("restrict-reason"), "Salaries");
    await userEvent.click(screen.getByTestId("restrict-submit"));
    expect(await screen.findByTestId("restricted-gld_hr")).toHaveTextContent("Not in force yet");
    expect(calls[0]![0]).toBe("PUT");
    expect(calls[0]![1]).toContain("/catalog/restricted-schemas/gld_hr");
    expect(calls[0]![2]).toEqual({ reason: "Salaries" });
  });

  it("asks before it lets everyone read a schema", async () => {
    const calls = show(true, [row("gld_hr")]);
    await userEvent.click(await screen.findByTestId("unrestrict-gld_hr"));
    expect(calls).toEqual([]);
    await userEvent.click(screen.getByTestId("unrestrict-confirm"));
    await waitFor(() => expect(calls[0]?.[0]).toBe("DELETE"));
    expect(await screen.findByText("No restricted schemas")).toBeInTheDocument();
  });

  it("only shows the list to engineers", async () => {
    show(false, [row("gld_hr")]);
    expect(await screen.findByTestId("restricted-gld_hr")).toHaveTextContent("Salaries");
    expect(screen.queryByTestId("restrict-submit")).toBeNull();
    expect(screen.queryByTestId("unrestrict-gld_hr")).toBeNull();
  });
});
