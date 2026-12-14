import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Pipeline } from "../api/types";
import { CreateScheduleForm } from "./Schedules";

// The environment picker fetches /catalog/environments; it has its own tests (Environments.test.tsx).
vi.mock("../components/EnvironmentField", () => ({ EnvironmentField: () => null }));

const PIPELINES: Pipeline[] = [
  { name: "markets_medallion", title: "Markets medallion", description: null, domain: null, steps: [], params: [], last_run: null },
];

afterEach(() => vi.unstubAllGlobals());

describe("CreateScheduleForm", () => {
  it("posts the schedule and shows the API's 422 detail inline", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(JSON.stringify({ detail: "cron expression needs 5 fields: minute hour day-of-month month day-of-week" }), { status: 422 }),
    );
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <CreateScheduleForm pipelines={PIPELINES} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(screen.getByTestId("schedule-name"), "nightly");
    await user.type(screen.getByTestId("schedule-cron"), "every day");
    await user.clear(screen.getByTestId("schedule-retries"));
    await user.type(screen.getByTestId("schedule-retries"), "2");
    await user.click(screen.getByTestId("schedule-create"));

    expect(await screen.findByTestId("schedule-error")).toHaveTextContent("cron expression needs 5 fields");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/schedules");
    expect(JSON.parse(String(init?.body))).toEqual({
      name: "nightly",
      pipeline: "markets_medallion",
      cron: "every day",
      timezone: "UTC",
      params: {},
      enabled: true,
      max_retries: 2,
      retry_delay_s: 60,
    });
  });

  it("rejects non-object JSON parameters before calling the API", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient();
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <CreateScheduleForm pipelines={PIPELINES} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(screen.getByTestId("schedule-name"), "x");
    await user.type(screen.getByTestId("schedule-cron"), "0 6 * * *");
    await user.type(screen.getByTestId("schedule-params"), "[[1]");
    await user.click(screen.getByTestId("schedule-create"));
    expect(await screen.findByTestId("schedule-error")).toHaveTextContent("JSON object");
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("creates a table-change trigger with the watched tables", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient();
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <CreateScheduleForm pipelines={PIPELINES} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(screen.getByTestId("schedule-name"), "on-silver");
    await user.selectOptions(screen.getByTestId("schedule-trigger-type"), "table");
    expect(screen.queryByTestId("schedule-cron")).toBeNull();
    await user.type(screen.getByTestId("schedule-watch-tables"), "slv_markets.ohlcv_daily, gld_x.y");
    await user.click(screen.getByTestId("schedule-create"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const body = JSON.parse(String(fetchMock.mock.calls[0]![1]?.body));
    expect(body.watch_tables).toEqual(["slv_markets.ohlcv_daily", "gld_x.y"]);
    expect(body).not.toHaveProperty("cron");
  });

  it("creates a file-arrival trigger with the landing path", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response("{}", { status: 201 }));
    vi.stubGlobal("fetch", fetchMock);
    render(
      <QueryClientProvider client={new QueryClient()}>
        <MemoryRouter>
          <CreateScheduleForm pipelines={PIPELINES} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(screen.getByTestId("schedule-name"), "on-orders");
    await user.selectOptions(screen.getByTestId("schedule-trigger-type"), "file");
    expect(screen.queryByTestId("schedule-cron")).toBeNull();
    await user.type(screen.getByTestId("schedule-watch-path"), " landing/orders/*.csv ");
    await user.click(screen.getByTestId("schedule-create"));
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const body = JSON.parse(String(fetchMock.mock.calls[0]![1]?.body));
    expect(body.watch_path).toBe("landing/orders/*.csv");
    expect(body).not.toHaveProperty("cron");
    expect(body).not.toHaveProperty("watch_tables");
  });
});
