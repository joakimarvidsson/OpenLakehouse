import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { FeatureView } from "../api/types";
import { BuildTrainingSetForm, CreateViewForm, OnlineCell, fmtDuration, parseDuration } from "./Features";

const VIEW: FeatureView = {
  id: "1",
  name: "px",
  description: "",
  source_table: "slv_markets.ohlcv_daily",
  entity_column: "symbol",
  time_column: "trade_date",
  features: ["close"],
  availability_lag_s: 86400,
  ttl_s: null,
  created_by: "eng",
  created_at: "2026-12-14T00:00:00Z",
  updated_by: null,
  updated_at: null,
};

function wrap(ui: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{ui}</MemoryRouter>
    </QueryClientProvider>,
  );
}

afterEach(() => vi.unstubAllGlobals());

describe("durations", () => {
  it("parses and formats", () => {
    expect(parseDuration("1d")).toBe(86400);
    expect(parseDuration(" 6h ")).toBe(21600);
    expect(parseDuration("90")).toBe(90);
    expect(parseDuration("1 week")).toBeNull();
    expect(parseDuration("-1d")).toBeNull();
    expect(fmtDuration(86400)).toBe("1d");
    expect(fmtDuration(5400)).toBe("90m");
    expect(fmtDuration(0)).toBe("0");
    expect(fmtDuration(null)).toBe("—");
  });
});

describe("CreateViewForm", () => {
  it("posts the definition and shows the API's 422 detail", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(JSON.stringify({ detail: "feature columns must be numeric: ['name']" }), { status: 422 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    wrap(<CreateViewForm />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("fv-name"), "px");
    await user.type(screen.getByTestId("fv-table"), "slv_markets.ohlcv_daily");
    await user.type(screen.getByTestId("fv-entity"), "symbol");
    await user.type(screen.getByTestId("fv-time"), "trade_date");
    await user.clear(screen.getByTestId("fv-lag"));
    await user.type(screen.getByTestId("fv-lag"), "1d");
    await user.type(screen.getByTestId("fv-ttl"), "30d");
    await user.type(screen.getByTestId("fv-features"), "close, name");
    await user.click(screen.getByTestId("fv-create"));
    expect(await screen.findByTestId("fv-error")).toHaveTextContent("must be numeric");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/features/views");
    expect(JSON.parse(String(init?.body))).toEqual({
      name: "px",
      description: "",
      source_table: "slv_markets.ohlcv_daily",
      entity_column: "symbol",
      time_column: "trade_date",
      features: ["close", "name"],
      availability_lag_s: 86400,
      ttl_s: 2592000,
    });
  });

  it("refuses an unreadable duration before calling the API", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    wrap(<CreateViewForm />);
    const user = userEvent.setup();
    for (const [id, v] of [
      ["fv-name", "px"],
      ["fv-table", "a.b"],
      ["fv-entity", "s"],
      ["fv-time", "t"],
      ["fv-features", "x"],
      ["fv-ttl", "a month"],
    ]) {
      await user.type(screen.getByTestId(id!), v!);
    }
    await user.click(screen.getByTestId("fv-create"));
    expect(await screen.findByTestId("fv-error")).toHaveTextContent("Durations");
    expect(fetchMock).not.toHaveBeenCalled();
  });
});

describe("BuildTrainingSetForm", () => {
  it("starts build_training_set with the chosen views and links the run", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(JSON.stringify({ id: "run-1", pipeline: "build_training_set", status: "queued" }), {
          status: 201,
          headers: { "content-type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    wrap(<BuildTrainingSetForm views={[VIEW, { ...VIEW, id: "2", name: "fund" }]} />);
    const user = userEvent.setup();
    expect(screen.getByTestId("ts-build")).toBeDisabled();
    await user.type(screen.getByTestId("ts-name"), "demo");
    await user.type(screen.getByTestId("ts-spine"), "gld_markets.fct_daily_features");
    await user.type(screen.getByTestId("ts-labels"), "target_ret_fwd_5d");
    await user.click(screen.getByTestId("ts-view-fund"));
    await user.click(screen.getByTestId("ts-view-px"));
    await user.click(screen.getByTestId("ts-build"));
    expect(await screen.findByTestId("ts-started")).toHaveTextContent("gld_ml.training_demo");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/pipelines/build_training_set/runs");
    expect(JSON.parse(String(init?.body)).params).toEqual({
      name: "demo",
      spine_table: "gld_markets.fct_daily_features",
      entity_column: "symbol",
      time_column: "trade_date",
      labels: "target_ret_fwd_5d",
      feature_views: "fund,px",
    });
  });
});

describe("OnlineCell", () => {
  const ONLINE = { entities: 1200, published_at: new Date().toISOString(), snapshot_id: 1 };

  it("puts a view online with publish_features and links the run", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(JSON.stringify({ id: "run-2", pipeline: "publish_features", status: "queued" }), {
          status: 201,
          headers: { "content-type": "application/json" },
        }),
    );
    vi.stubGlobal("fetch", fetchMock);
    wrap(<OnlineCell view={{ ...VIEW, online: null }} canEdit />);
    expect(screen.queryByText("Take offline")).toBeNull();
    await userEvent.setup().click(screen.getByText("Put online"));
    expect(await screen.findByText("Follow the run")).toHaveAttribute("href", "/pipelines/runs/run-2");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/pipelines/publish_features/runs");
    expect(JSON.parse(String(init?.body)).params).toEqual({ feature_views: "px" });
  });

  it("shows how many entities are online, and takes the view offline", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<OnlineCell view={{ ...VIEW, online: ONLINE }} canEdit />);
    expect(screen.getByTestId("online-px")).toHaveTextContent("1,200 entities");
    await userEvent.setup().click(screen.getByText("Take offline"));
    const [url, init] = fetchMock.mock.calls[0]!;
    expect([url, init?.method]).toEqual(["/api/features/views/px/online", "DELETE"]);
  });

  it("offers no buttons to people who cannot change views", () => {
    wrap(<OnlineCell view={{ ...VIEW, online: ONLINE }} canEdit={false} />);
    expect(screen.queryByRole("button")).toBeNull();
  });
});
