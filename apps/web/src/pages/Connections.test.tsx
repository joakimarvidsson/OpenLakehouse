import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Connection } from "../api/types";
import { IngestPanel } from "../components/Ingest";
import { ConnectionFormView } from "./Connections";

const SECRET = "dummy-header-secret-123";

afterEach(() => vi.unstubAllGlobals());

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>,
  );
}

const saved = (over: Partial<Connection> = {}): Connection => ({
  id: "c1",
  name: "api-x",
  kind: "http",
  description: "",
  config: { base_url: "https://api.example.com", headers: {}, auth: { type: "api_key", name: "X-Api-Key", location: "header" }, test_path: "" },
  has_secret: true,
  created_by: "admin",
  created_at: "2026-10-11T10:00:00Z",
  updated_at: "2026-10-11T10:00:00Z",
  ...over,
});

describe("ConnectionFormView", () => {
  it("sends the secret once, then clears it and never shows it", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(saved()), { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const { container } = wrap(<ConnectionFormView />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("connection-name"), "api-x");
    await user.selectOptions(screen.getByTestId("connection-kind"), "http");
    await user.type(screen.getByTestId("connection-base-url"), "https://api.example.com");
    await user.selectOptions(screen.getByTestId("connection-auth-type"), "api_key");
    await user.type(screen.getByTestId("connection-auth-name"), "X-Api-Key");
    const secret = screen.getByTestId("connection-secret") as HTMLInputElement;
    expect(secret.type).toBe("password");
    await user.type(secret, SECRET);
    await user.click(screen.getByTestId("connection-save"));

    expect(await screen.findByTestId("connection-saved")).toHaveTextContent("api-x");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/connections");
    const body = JSON.parse(String(init?.body));
    expect(body.secret).toBe(SECRET);
    expect(JSON.stringify(body.config)).not.toContain(SECRET);
    // after save the form is reset and the write-only value is nowhere in the DOM or any field
    expect(screen.getByTestId("connection-name")).toHaveValue("");
    expect(container.innerHTML).not.toContain(SECRET);
    for (const el of container.querySelectorAll("input, textarea")) expect((el as HTMLInputElement).value).not.toContain(SECRET);
  });

  it("edits without prefilling the secret; blank keeps the stored secret", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(saved()), { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    const onDone = vi.fn();
    wrap(<ConnectionFormView initial={saved()} onDone={onDone} />);
    const secret = screen.getByTestId("connection-secret") as HTMLInputElement;
    expect(secret.value).toBe("");
    expect(secret.placeholder).toMatch(/keep the stored secret/);
    expect(secret.required).toBe(false);
    expect(screen.getByTestId("connection-name")).toBeDisabled();
    const user = userEvent.setup();
    await user.click(screen.getByTestId("connection-save"));
    await waitFor(() => expect(onDone).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/connections/c1");
    expect(init?.method).toBe("PATCH");
    const body = JSON.parse(String(init?.body));
    expect(body).not.toHaveProperty("secret");
    expect(body.config.auth).toEqual({ type: "api_key", name: "X-Api-Key", location: "header" });
  });

  it("shows the API's 422 detail inline", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ detail: "invalid http config: headers: header 'Authorization' looks like a credential" }), { status: 422 })));
    wrap(<ConnectionFormView />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("connection-name"), "api-y");
    await user.selectOptions(screen.getByTestId("connection-kind"), "http");
    await user.type(screen.getByTestId("connection-base-url"), "https://api.example.com");
    await user.click(screen.getByTestId("connection-save"));
    expect(await screen.findByTestId("connection-error")).toHaveTextContent("looks like a credential");
  });
});

describe("IngestPanel", () => {
  it("posts ingest_file params with the brz_ prefix and shows a 422 inline", async () => {
    const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.startsWith("/api/files/landing")) return new Response(JSON.stringify([{ path: "landing/t/a.csv", size: 10, modified: null }]), { status: 200 });
      return new Response(JSON.stringify({ detail: "cannot infer format from the file name; set format to csv, json, jsonl or parquet" }), { status: 422 });
    });
    vi.stubGlobal("fetch", fetchMock);
    wrap(<IngestPanel connections={[]} />);
    const user = userEvent.setup();
    await user.click(await screen.findByText("landing/t/a.csv"));
    expect(screen.getByTestId("ingest-file-source")).toHaveValue("landing/t/a.csv");
    await user.type(screen.getByTestId("ingest-target-namespace"), "ui_test");
    await user.type(screen.getByTestId("ingest-target-table"), "orders");
    expect(screen.getByTestId("ingest-target-namespace")).toHaveValue("brz_ui_test"); // normalised on blur
    await user.click(screen.getByTestId("ingest-run"));

    expect(await screen.findByTestId("ingest-error")).toHaveTextContent("cannot infer format");
    const call = fetchMock.mock.calls.find(([u]) => u === "/api/pipelines/ingest_file/runs")!;
    expect(JSON.parse(String(call[1]?.body))).toEqual({
      params: { target_namespace: "brz_ui_test", target_table: "orders", mode: "append", source: "landing/t/a.csv", format: "auto" },
    });
  });

  it("validates client-side before calling the API", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response("[]", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<IngestPanel connections={[]} />);
    const user = userEvent.setup();
    await user.selectOptions(screen.getByTestId("ingest-source"), "sql");
    await user.type(screen.getByTestId("ingest-target-namespace"), "brz_x");
    await user.type(screen.getByTestId("ingest-target-table"), "t");
    await user.click(screen.getByTestId("ingest-run"));
    expect(await screen.findByTestId("ingest-error")).toHaveTextContent("postgres or mysql connection");
    expect(fetchMock.mock.calls.some(([u]) => String(u).includes("/pipelines/"))).toBe(false);
  });

  it("follows the changes of a table: no mode to choose, and the database's side is explained", async () => {
    vi.stubGlobal("fetch", vi.fn(async (_url: string, _init?: RequestInit) => new Response("[]", { status: 200 })));
    wrap(<IngestPanel connections={[]} />);
    const user = userEvent.setup();
    await user.selectOptions(screen.getByTestId("ingest-source"), "sql");
    await user.type(screen.getByTestId("ingest-sql-table"), "shop.orders");
    expect(screen.getByTestId("ingest-mode")).toBeInTheDocument();
    await user.click(screen.getByTestId("ingest-sql-follow"));
    expect(screen.queryByTestId("ingest-mode")).toBeNull();
    expect(screen.queryByTestId("ingest-incremental-column")).toBeNull();
    expect(screen.getByText(/CREATE PUBLICATION openlakehouse FOR TABLE shop\.orders/)).toBeInTheDocument();
    await user.click(screen.getByTestId("ingest-sql-from-query"));
    expect(screen.getByTestId("ingest-mode")).toBeInTheDocument();
  });
});
