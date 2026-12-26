// What comes next in the rows of a query (ADR-0165).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import { api } from "../api/endpoints";
import type { Cell, SeriesForecastResult } from "../api/types";
import { canForecast, SeriesForecast, seriesRows } from "./SeriesForecast";

vi.mock("./Chart", () => ({ WidgetChart: () => <div data-testid="chart" /> }));

const COLUMNS = [
  { name: "month", type: "DATE" },
  { name: "inflation_pct", type: "DOUBLE" },
];
const ROWS: Cell[][] = Array.from({ length: 12 }, (_, i) => [`2025-${String(i + 1).padStart(2, "0")}-01`, 3 + i / 10]);
const RESULT: SeriesForecastResult = {
  date: "month",
  value: "inflation_pct",
  period: "month",
  history: ROWS as [string, number][],
  forecast: [
    { date: "2026-01-01", when: "Jan 2026", value: 4.1, low: 3.6, high: 4.6 },
    { date: "2026-02-01", when: "Feb 2026", value: 4.1, low: 3.4, high: 4.8 },
  ],
  method: "the last value",
  off_by_pct: 4.2,
  maybe_incomplete: "Dec 2025",
};

const show = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { mutations: { retry: false } } })}>
      <SeriesForecast columns={COLUMNS} rows={ROWS} />
    </QueryClientProvider>,
  );

beforeEach(() => vi.restoreAllMocks());

test("it is offered for dates with numbers, and only with enough of them", () => {
  expect(canForecast(COLUMNS, ROWS)).toBe(true);
  expect(canForecast(COLUMNS, ROWS.slice(0, 9))).toBe(false);
  expect(canForecast([{ name: "country", type: "VARCHAR" }, COLUMNS[1]!], ROWS)).toBe(false);
  expect(canForecast([COLUMNS[0]!, { name: "name", type: "VARCHAR" }], ROWS)).toBe(false);
  expect(canForecast([{ name: "year", type: "INTEGER" }, COLUMNS[1]!], ROWS)).toBe(true);
  expect(canForecast([{ name: "year", type: "INTEGER" }], ROWS)).toBe(false);
});

test("the chart goes on where the past ends", () => {
  const rows = seriesRows(RESULT);
  expect(rows).toHaveLength(14);
  expect(rows[11]).toEqual(["2025-12-01", 4.1, 4.1, 4.1, 4.1]);
  expect(rows[12]).toEqual(["2026-01-01", null, 4.1, 3.6, 4.6]);
});

test("a click shows the values with their range, and how far off they were", async () => {
  const ask = vi.spyOn(api, "forecastRows").mockResolvedValue(RESULT);
  show();
  fireEvent.click(screen.getByTestId("series-forecast-run"));
  const found = await screen.findByTestId("series-forecast-result");
  expect(ask).toHaveBeenCalledWith(["month", "inflation_pct"], ROWS);
  expect(found.textContent).toContain("Feb 20264.13.4 to 4.8");
  expect(found.textContent).toContain("off by 4.2%");
  expect(found.textContent).toContain("Dec 2025 is not over yet");
  fireEvent.click(screen.getByTestId("series-forecast-run"));
  await waitFor(() => expect(screen.queryByTestId("series-forecast-result")).toBeNull());
});

test("what is wrong with the rows is said", async () => {
  vi.spyOn(api, "forecastRows").mockRejectedValue(new Error("No forecast: there are several values for 2025-01-01"));
  show();
  fireEvent.click(screen.getByTestId("series-forecast-run"));
  expect((await screen.findByRole("alert")).textContent).toContain("several values for 2025-01-01");
});
