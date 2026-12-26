import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import type { MetricReviewResult } from "../api/types";
import { MetricReview } from "./MetricReview";

const RESULT: MetricReviewResult = {
  period: "month",
  since: "2026-11-01",
  until: "2026-12-01",
  before: "2026-10-01",
  metrics: [
    { metric: "visits", unit: "", value: 125, before: 180, change_pct: -30.6, usual: { low: 170, high: 190, periods: 12 }, unusual: true },
    { metric: "revenue", unit: "EUR", value: 25, before: null, change_pct: null, usual: null, unusual: false },
    { metric: "costs", unit: "", error: "Table x not found" },
  ],
  without_time: ["total"],
  left_out: 0,
};

afterEach(() => vi.unstubAllGlobals());

it("shows the unusual metrics first, when asked", async () => {
  const fetch = vi.fn(async (_url: string) => new Response(JSON.stringify(RESULT)));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <MetricReview />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  expect(fetch).not.toHaveBeenCalled();
  const user = userEvent.setup();
  await user.selectOptions(screen.getByTestId("metric-review-period"), "month");
  await user.click(screen.getByTestId("metric-review-ask"));
  const result = await screen.findByTestId("metric-review-result");
  expect(fetch.mock.calls[0]?.[0]).toBe("/api/metric-definitions/review?period=month");
  expect(result).toHaveTextContent("1 unusual in the last complete month (2026-11-01 to 2026-11-30).");
  const rows = within(result).getAllByRole("row").slice(1);
  expect(rows.map((r) => r.textContent)).toEqual([
    "visits125 180-30.6%170 to 190unusual",
    "revenue25 EUR––too little history",
    "costsCould not be read: Table x not found",
  ]);
  expect(result).toHaveTextContent("Without a time column: total.");
});
