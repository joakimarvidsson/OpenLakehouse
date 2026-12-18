import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { TableDetail } from "../api/types";
import { EnvironmentProvider } from "../lib/environment";
import { SchemaTab } from "./DataExplorer";

const role = vi.hoisted(() => ({ value: "engineer" }));
vi.mock("../lib/auth", () => ({
  useUser: () => ({ id: "u1", username: "u", role: role.value }),
  useAuth: () => ({ logout: () => {} }),
  hasRole: (u: { role: string }, min: string) => {
    const order = ["viewer", "analyst", "engineer", "admin"];
    return order.indexOf(u.role) >= order.indexOf(min);
  },
}));

const TABLE = {
  namespace: "gld_markets",
  name: "daily_close",
  properties: {},
  schema: [
    { id: 1, name: "symbol", type: "string", required: false, doc: null },
    {
      id: 2,
      name: "close_usd",
      type: "double",
      required: false,
      doc: "Close.",
    },
  ],
} as unknown as TableDetail;

const DRAFT = {
  table: "gld_markets.daily_close",
  environment: "prod",
  comment: { current: "", suggested: "Daily closing prices." },
  columns: [
    {
      name: "symbol",
      type: "string",
      current: "",
      suggested: "Ticker symbol.",
    },
    { name: "close_usd", type: "double", current: "Close.", suggested: "" },
  ],
  model: "bonsai-2:9b",
  provider: "local",
  writes: false,
};

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function mockFetch(
  handler: (url: string, init?: RequestInit) => Response | undefined,
) {
  const calls: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push({ url, init });
      return handler(url, init) ?? json([]);
    }),
  );
  return calls;
}

function wrap() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <EnvironmentProvider>
          <SchemaTab t={TABLE} />
        </EnvironmentProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  role.value = "engineer";
});

describe("SchemaTab descriptions", () => {
  it("drafts with the model, lets the engineer edit, and saves in one request", async () => {
    const calls = mockFetch((url) => {
      if (url.startsWith("/api/assistant/describe")) return json(DRAFT);
      if (url.includes("/docs"))
        return json({
          ...TABLE,
          properties: { comment: "Daily closing prices." },
        });
      return undefined;
    });
    wrap();
    await userEvent.click(screen.getByTestId("describe-table"));
    expect(await screen.findByTestId("docs-via")).toHaveTextContent(
      "bonsai-2:9b via local",
    );
    expect(screen.getByTestId("docs-comment")).toHaveValue(
      "Daily closing prices.",
    );
    expect(screen.getByTestId("docs-col-symbol")).toHaveValue("Ticker symbol.");
    expect(screen.getByTestId("docs-col-close_usd")).toHaveValue("Close."); // kept when the model had nothing
    await userEvent.clear(screen.getByTestId("docs-col-symbol"));
    await userEvent.type(screen.getByTestId("docs-col-symbol"), "Ticker.");
    await userEvent.click(screen.getByTestId("docs-save"));
    await waitFor(() =>
      expect(screen.queryByTestId("docs-save")).not.toBeInTheDocument(),
    );
    const put = calls.find((c) =>
      c.url.includes("/catalog/tables/gld_markets/daily_close/docs"),
    );
    expect(put?.init?.method).toBe("PUT");
    expect(JSON.parse(String(put?.init?.body))).toEqual({
      comment: "Daily closing prices.",
      columns: { symbol: "Ticker.", close_usd: "Close." },
    });
  });

  it("lets a viewer see a draft but not save it", async () => {
    role.value = "viewer";
    mockFetch((url) =>
      url.startsWith("/api/assistant/describe") ? json(DRAFT) : undefined,
    );
    wrap();
    expect(screen.queryByTestId("docs-edit")).not.toBeInTheDocument();
    await userEvent.click(screen.getByTestId("describe-table"));
    expect(await screen.findByTestId("docs-readonly")).toBeInTheDocument();
    expect(screen.queryByTestId("docs-save")).not.toBeInTheDocument();
  });

  it("shows why a draft failed", async () => {
    mockFetch((url) =>
      url.startsWith("/api/assistant/describe")
        ? json({ detail: "The assistant is not configured" }, 503)
        : undefined,
    );
    wrap();
    await userEvent.click(screen.getByTestId("describe-table"));
    expect(await screen.findByTestId("describe-error")).toHaveTextContent(
      "not configured",
    );
  });
});
