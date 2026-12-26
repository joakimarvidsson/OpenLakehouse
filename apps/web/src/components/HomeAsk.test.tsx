import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes, useLocation } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { HomeAsk, HomeGoals } from "./HomeAsk";

let role = "analyst";
let news: object[] = [];
vi.mock("../lib/auth", async (load) => ({ ...(await load<object>()), useUser: () => ({ username: "ann", role }) }));

afterEach(() => vi.unstubAllGlobals());

const metric = (name: string, goal: object | null) => ({ name, goal, time_column: "day", dimensions: [], unit: "", updated_at: null });
const progress = { unit: "", period: "month", direction: "at_least", goal: 10, since: "2026-12-01", until: "2027-01-01", data_until: null, so_far: 12, expected: 20, low: null, high: null, status: "reached" };

function Asked() {
  return <p data-testid="asked">{(useLocation().state as { ask: string }).ask}</p>;
}

function show(metrics: object[], configured = true) {
  const urls: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) => {
      urls.push(url);
      const name = url.match(/definitions\/(\w+)\/goal/)?.[1];
      const body = url.includes("/pipelines/news") ? news : url.includes("/assistant/status") ? { configured } : name ? { ...progress, metric: name } : metrics;
      return new Response(JSON.stringify(body), { status: name === "broken" ? 400 : 200 });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Routes>
          <Route path="/" element={<><HomeAsk /><HomeGoals /></>} />
          <Route path="/assistant" element={<Asked />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return urls;
}

it("takes a question to the assistant", async () => {
  role = "analyst";
  show([]);
  const user = userEvent.setup();
  await user.type(await screen.findByTestId("home-ask-input"), "Who spends the most?{Enter}");
  expect(screen.getByTestId("asked")).toHaveTextContent("Who spends the most?");
});

it("suggests questions that fit, and shows how the goals are doing", async () => {
  role = "analyst";
  show([metric("visits", null), metric("revenue", { period: "month" }), metric("broken", { period: "month" })]);
  expect(await screen.findByTestId("goal-revenue")).toHaveTextContent("reached");
  expect(screen.queryByTestId("goal-broken")).toBeNull();
  expect(screen.getByRole("button", { name: "What will visits be next month?" })).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Are we on track to reach our goals?" }));
  expect(screen.getByTestId("asked")).toHaveTextContent("Are we on track to reach our goals?");
});

it("asks a viewer nothing that a viewer may not know", async () => {
  role = "viewer";
  const urls = show([metric("revenue", { period: "month" })]);
  expect(await screen.findByRole("button", { name: "What data do we have?" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /next month|on track|unusual/ })).toBeNull();
  expect(urls.some((u) => u.endsWith("/goal"))).toBe(false);
});

it("shows nothing without an assistant and without goals", async () => {
  role = "analyst";
  const urls = show([metric("visits", null)], false);
  await vi.waitFor(() => expect(urls.length).toBeGreaterThan(1));
  expect(screen.queryByTestId("home-ask")).toBeNull();
  expect(screen.queryByTestId("home-goals")).toBeNull();
});

it("asks what is new once there is news", async () => {
  role = "analyst";
  news = [{ title: "Price of gold" }];
  show([]);
  expect(await screen.findByRole("button", { name: "What is new in the data?" })).toBeInTheDocument();
  news = [];
});
