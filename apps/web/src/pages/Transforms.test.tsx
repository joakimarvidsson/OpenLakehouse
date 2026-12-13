import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { SqlModel } from "../api/types";
import { ModelEditor } from "./Transforms";

afterEach(() => vi.unstubAllGlobals());

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>,
  );
}

const MODEL: SqlModel = {
  id: "m1",
  project: "lab",
  name: "summary",
  namespace: "mdl_lab",
  table: "mdl_lab.summary",
  sql: "SELECT * FROM {{ ref('clean') }}",
  description: "",
  tests: [{ type: "unique", column: "symbol" }],
  materialization: "table",
  unique_key: [],
  depends_on: ["clean"],
  created_by: "eng",
  created_at: "2026-12-13T00:00:00Z",
  updated_by: null,
  updated_at: null,
};

describe("ModelEditor", () => {
  it("creates a model with parsed tests under the project", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(MODEL), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const onSaved = vi.fn();
    wrap(<ModelEditor project="research lab" model={null} canEdit canPreview onSaved={onSaved} />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("model-name"), "summary");
    await user.click(screen.getByTestId("model-save"));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/projects/research%20lab/models");
    const body = JSON.parse(String(init?.body));
    expect(body.name).toBe("summary");
    expect(body.tests).toEqual([
      { type: "unique", column: "symbol" },
      { type: "min_rows", min_rows: 1 },
    ]);
  });

  it("sends incremental settings with the unique key", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(MODEL), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const onSaved = vi.fn();
    wrap(<ModelEditor project="p" model={null} canEdit canPreview onSaved={onSaved} />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("model-name"), "inc");
    await user.selectOptions(screen.getByTestId("model-materialization"), "incremental");
    expect(screen.getByTestId("model-incremental-hint")).toHaveTextContent("is_incremental()");
    await user.type(screen.getByTestId("model-unique-key"), "symbol, trade_date");
    await user.click(screen.getByTestId("model-save"));
    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const body = JSON.parse(String(fetchMock.mock.calls[0]![1]?.body));
    expect(body.materialization).toBe("incremental");
    expect(body.unique_key).toEqual(["symbol", "trade_date"]);
  });

  it("rejects bad names and bad tests JSON before calling the API", async () => {
    const fetchMock = vi.fn(async () => new Response("{}", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<ModelEditor project="p" model={null} canEdit canPreview />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("model-name"), "Bad-Name");
    await user.click(screen.getByTestId("model-save"));
    expect(await screen.findByTestId("model-error")).toHaveTextContent("lower-case");
    await user.clear(screen.getByTestId("model-name"));
    await user.type(screen.getByTestId("model-name"), "ok");
    await user.clear(screen.getByTestId("model-tests"));
    await user.type(screen.getByTestId("model-tests"), "not json");
    await user.click(screen.getByTestId("model-save"));
    expect(await screen.findByTestId("model-error")).toHaveTextContent("JSON");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("is read-only for analysts but offers preview and shows refs", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(
          JSON.stringify({ compiled_sql: "SELECT 1", columns: [{ name: "a", type: "INTEGER" }], rows: [[1]], row_count: 1, truncated: false, elapsed_ms: 3 }),
          { status: 200 },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    wrap(<ModelEditor project="p" model={MODEL} canEdit={false} canPreview />);
    expect(screen.queryByTestId("model-save")).toBeNull();
    expect(screen.queryByTestId("model-build")).toBeNull();
    expect(screen.getByTestId("model-refs")).toHaveTextContent("clean");
    await userEvent.setup().click(screen.getByTestId("model-preview"));
    expect(await screen.findByTestId("model-preview-result")).toHaveTextContent("1 row(s)");
    expect(fetchMock.mock.calls[0]![0]).toBe("/api/projects/p/models/summary/preview");
  });
});
