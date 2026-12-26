import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RealData } from "./RealData";

let role = "engineer";
vi.mock("../lib/auth", async (load) => ({ ...(await load<object>()), useUser: () => ({ username: "ann", role }) }));

afterEach(() => vi.unstubAllGlobals());

let bodies: unknown[] = [];

const source = (name: string, state: string, more: object = {}) => ({
  pipeline: `${name}_medallion`,
  title: name,
  description: `Loads ${name}.`,
  state,
  blocked: null,
  terms: null,
  run_id: state === "not_loaded" ? null : "r1",
  loaded_at: state === "loaded" ? "2026-12-26T05:00:00Z" : null,
  dashboard_template: `${name}-board`,
  refresh: { name: `Keep ${name} up to date`, cron: "0 6 * * *", timezone: "UTC", params: { days: 30 } },
  schedule: null,
  ...more,
});

function show(sources: object[], boards: object[] = [], untilLoaded = false) {
  const posts: string[] = [];
  bodies = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const path = url.replace(/^.*\/api/, "");
      if (init?.method === "POST") {
        posts.push(path);
        bodies.push(JSON.parse(String(init.body ?? "null")));
      }
      const body =
        path === "/pipelines/sources" ? sources
        : path === "/dashboards" ? boards
        : path === "/dashboard-templates" ? [{ name: "weather-board", title: "Weather overview" }]
        : { id: "new" };
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }),
  );
  const Where = () => <p data-testid="where">{useLocation().pathname}</p>;
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <Where />
        <Routes>
          <Route path="*" element={<RealData untilLoaded={untilLoaded} />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return posts;
}

const LIST = [
  source("weather", "loaded"),
  source("debt", "not_loaded"),
  source("yields", "failed"),
  source("countries", "loading"),
  source("filings", "not_loaded", { blocked: "Set OLH_SEC_CONTACT first" }),
  source("numerai", "not_loaded", { terms: "https://example.com/terms" }),
];

describe("RealData", () => {
  it("loads one source, or all that are missing and can be loaded", async () => {
    role = "engineer";
    const posts = show(LIST);
    await userEvent.click(await screen.findByRole("button", { name: "Load debt" }));
    await vi.waitFor(() => expect(posts).toEqual(["/pipelines/debt_medallion/runs"]));
    expect(screen.getByTestId("real-data-count")).toHaveTextContent("1 of 6 loaded");
    const all = screen.getByTestId("load-all");
    expect(all).toHaveTextContent("Load all 2");
    await vi.waitFor(() => expect(all).toBeEnabled());
    await userEvent.click(all);
    await vi.waitFor(() => expect(posts.slice(1)).toEqual(["/pipelines/debt_medallion/runs", "/pipelines/yields_medallion/runs"])); // not the one with terms
    const withTerms = screen.getByTestId("source-numerai_medallion");
    expect(within(withTerms).getByRole("link", { name: "Terms" })).toHaveAttribute("href", "https://example.com/terms");
    expect(within(withTerms).getByRole("button", { name: "Load numerai" })).toBeInTheDocument();
  });

  it("says which setting is missing instead of offering a run that is refused", async () => {
    role = "engineer";
    show(LIST);
    const item = await screen.findByTestId("source-filings_medallion");
    expect(item).toHaveTextContent("Set OLH_SEC_CONTACT first");
    expect(within(item).queryByRole("button")).toBeNull();
    expect(within(screen.getByTestId("source-countries_medallion")).queryByRole("button")).toBeNull();
  });

  it("opens the dashboard that is there, and makes one otherwise", async () => {
    role = "analyst";
    const posts = show(LIST, [{ id: "d7", name: "Weather overview" }]);
    await userEvent.click(await screen.findByRole("button", { name: "Open the dashboard of weather" }));
    await vi.waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/dashboards/d7"));
    expect(posts).toEqual([]);
    expect(screen.queryByRole("button", { name: /^Load/ })).toBeNull(); // only engineers start pipelines
  });

  it("makes the dashboard when there is none", async () => {
    role = "engineer";
    const posts = show([source("weather", "loaded")]);
    await userEvent.click(await screen.findByRole("button", { name: "Open the dashboard of weather" }));
    await vi.waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/dashboards/new"));
    expect(posts).toEqual(["/dashboard-templates/weather-board"]);
  });

  it("keeps loaded data up to date with the schedule of the source", async () => {
    role = "engineer";
    const next = new Date(Date.now() + 5 * 3600_000).toISOString();
    const posts = show([
      ...LIST,
      source("crypto", "loaded"),
      source("markets", "loaded", { schedule: { id: "s1", enabled: true, next_run_at: next } }),
      source("positions", "loaded", { schedule: { id: "s2", enabled: false, next_run_at: null } }),
    ]);
    await userEvent.click(await screen.findByRole("button", { name: "Keep weather up to date" }));
    await vi.waitFor(() => expect(posts).toEqual(["/schedules"]));
    expect(bodies[0]).toEqual({ pipeline: "weather_medallion", name: "Keep weather up to date", cron: "0 6 * * *", timezone: "UTC", params: { days: 30 } });
    const all = screen.getByTestId("keep-all");
    expect(all).toHaveTextContent("Keep all 2 up to date"); // not those that have a schedule, nor what is not loaded
    await vi.waitFor(() => expect(all).toBeEnabled());
    await userEvent.click(all);
    await vi.waitFor(() => expect(posts).toHaveLength(3));
    expect(screen.getByTestId("source-markets_medallion")).toHaveTextContent("next update 5 h from now");
    expect(screen.getByTestId("source-positions_medallion")).toHaveTextContent("schedule is off");
    expect(screen.queryByRole("button", { name: "Keep positions up to date" })).toBeNull();
  });

  it("goes away on the home page once everything is loaded", async () => {
    show([source("weather", "loaded")], [], true);
    await vi.waitFor(() => expect(screen.queryByTestId("real-data")).toBeNull());
  });
});
