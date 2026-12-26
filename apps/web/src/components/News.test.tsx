import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { News } from "./News";

const user = vi.hoisted(() => ({ role: "analyst" }));
vi.mock("../lib/auth", async (original) => ({ ...(await original<object>()), useUser: () => user }));

afterEach(() => {
  vi.unstubAllGlobals();
  user.role = "analyst";
});

function show(news: unknown) {
  const fetch = vi.fn(async () => new Response(JSON.stringify(news), { status: 200, headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <News />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetch;
}

const RATE = {
  pipeline: "central_banks_medallion",
  title: "Interest rate of the central bank of Japan",
  shown: "1.50%",
  unit: "%",
  when: "Dec 2026",
  change: 0.25,
  change_shown: "+0.25 points",
  year_before_shown: "0.75%",
  notes: ["the highest since Mar 1995"],
  score: 0.9,
  table: "gld_central_banks.fct_country_month",
  recent: [0.75, 1, 1.25, 1.5],
};

describe("News", () => {
  it("shows each number with what stands out, its table and a question for the assistant", async () => {
    show([RATE, ...Array.from({ length: 9 }, (_, i) => ({ ...RATE, title: `n${i}`, notes: [], change: 0, year_before_shown: null }))]);
    expect(await screen.findAllByTestId("news-item")).toHaveLength(8);
    expect(screen.getByText("The highest since Mar 1995")).toBeInTheDocument();
    expect(screen.getByText("Dec 2026: +0.25 points, 0.75% a year before")).toBeInTheDocument();
    expect(screen.getAllByText("Dec 2026: no change")).toHaveLength(7);
    expect(screen.getByRole("link", { name: "Table of n0" })).toHaveAttribute("href", "/data/gld_central_banks/fct_country_month");
    const ask = screen.getByRole("link", { name: `Ask about ${RATE.title}` }).getAttribute("href") ?? "";
    expect(decodeURIComponent(ask)).toContain("Interest rate of the central bank of Japan, 1.50% (Dec 2026)");
    fireEvent.click(screen.getByTestId("news-all"));
    expect(screen.getAllByTestId("news-item")).toHaveLength(10);
  });

  it("writes the unit of an amount smaller, so that the number stands out", async () => {
    show([{ ...RATE, title: "Price of gold", shown: "3,821 USD per ounce", unit: "USD per ounce" }]);
    expect(await screen.findByText("3,821")).toBeInTheDocument();
    expect(screen.getByText("USD per ounce")).toBeInTheDocument();
  });

  it("is not there before data is loaded, and does not ask for people who may not read rows", async () => {
    const empty = show([]);
    await vi.waitFor(() => expect(empty).toHaveBeenCalled());
    expect(screen.queryByTestId("home-news")).toBeNull();
    user.role = "viewer";
    expect(show([RATE])).not.toHaveBeenCalled();
  });

  it("schedules a summary for every weekday morning, once", async () => {
    let tasks: object[] = [];
    const posted: Record<string, string>[] = [];
    const answer = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (String(url).includes("/assistant/status")) return answer({ configured: true });
        if (!String(url).includes("/assistant/tasks")) return answer([RATE]);
        if (init?.method === "POST") {
          posted.push(JSON.parse(String(init.body)));
          tasks = [{ ...posted[0], id: "t1", enabled: true }];
          return answer(tasks[0]);
        }
        return answer(tasks);
      }),
    );
    render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <News />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    fireEvent.click(await screen.findByTestId("news-morning"));
    expect(await screen.findByTestId("news-scheduled")).toHaveTextContent("Monday to Friday at 07:00");
    expect(posted).toHaveLength(1);
    expect(posted[0]).toMatchObject({ question: "What is new in the data?", cron: "0 7 * * 1-5" });
    expect(screen.queryByTestId("news-morning")).toBeNull();
  });
});
