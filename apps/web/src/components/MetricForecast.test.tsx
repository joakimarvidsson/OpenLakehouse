import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { Metric, MetricForecastResult } from "../api/types";
import { MetricForecast } from "./MetricForecast";

vi.mock("./Chart", () => ({ WidgetChart: ({ rows }: { rows: unknown[][] }) => <pre data-testid="chart">{JSON.stringify(rows)}</pre> }));

const RESULT: MetricForecastResult = {
  metric: "revenue",
  unit: "EUR",
  period: "week",
  history: Array.from({ length: 20 }, (_, i): [string, number] => [`past-${i}`, i]),
  forecast: [
    { since: "2026-12-21", until: "2026-12-28", value: 100, low: 90, high: 110, current: true },
    { since: "2026-12-28", until: "2027-01-04", value: 104.5, low: 91, high: 118, current: false },
  ],
  total: 204.5,
  method: "the trend",
  off_by_pct: 6.5,
  late: false,
};

afterEach(() => vi.unstubAllGlobals());

it("shows the forecast with its range and how far off it usually is", async () => {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => new Response(JSON.stringify(RESULT)));
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MetricForecast metric={{ name: "revenue", updated_at: "x" } as Metric} />
    </QueryClientProvider>,
  );
  const user = userEvent.setup();
  await user.selectOptions(screen.getByTestId("metric-forecast-period"), "week");
  expect(fetch).not.toHaveBeenCalled();
  await user.click(screen.getByTestId("metric-forecast-ask"));
  const result = await screen.findByTestId("metric-forecast-result");
  expect(fetch.mock.calls[0]?.[0]).toBe("/api/metric-definitions/revenue/forecast");
  expect(fetch.mock.calls[0]?.[1]?.body).toBe('{"period":"week"}');
  const rows = within(result).getAllByRole("row").slice(1);
  expect(rows.map((r) => r.textContent)).toEqual([
    "2026-12-21 to 2026-12-27 (now, all of it)100 EUR90 to 110",
    "2026-12-28 to 2027-01-03 104.5 EUR91 to 118",
    "Together204.5 EUR",
  ]);
  expect(result).toHaveTextContent("Method: the trend, the closest of a few that were tried on the recent past. It was off by 6.5% there.");
  const drawn = JSON.parse(screen.getByTestId("chart").textContent ?? "[]");
  expect(drawn).toHaveLength(14); // 12 of the past
  expect(drawn[11]).toEqual(["past-19", 19, 19, 19, 19]);
  expect(drawn[12]).toEqual(["2026-12-21", null, 100, 90, 110]);
});
