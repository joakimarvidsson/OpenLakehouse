import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, it, vi } from "vitest";
import type { Metric, MetricChangeResult } from "../api/types";
import { dates, MetricWhy } from "./MetricWhy";

const METRIC = { name: "revenue", unit: "EUR", time_column: "day", dimensions: ["country"], updated_at: null } as unknown as Metric;
const RESULT: MetricChangeResult = {
  metric: "revenue",
  unit: "EUR",
  before: { since: "2026-10-01", until: "2026-11-01", value: 180 },
  after: { since: "2026-11-01", until: "2026-12-01", value: 125 },
  change: -55,
  change_pct: -30.6,
  adds_up: true,
  dimensions: [
    {
      by: "country",
      groups: 9,
      rows: [
        { value: "SE", before: 100, after: 40, change: -60, change_pct: -60 },
        { value: null, before: null, after: 5, change: 5, change_pct: null },
      ],
      others: 0,
    },
  ],
  summary: "",
};

afterEach(() => vi.unstubAllGlobals());

function show(answer: Response) {
  const fetch = vi.fn(async (_url: string, _init?: RequestInit) => answer);
  vi.stubGlobal("fetch", fetch);
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MetricWhy metric={METRIC} />
    </QueryClientProvider>,
  );
  return fetch;
}

it("asks only when told to, and shows which groups made the difference", async () => {
  const fetch = show(new Response(JSON.stringify(RESULT)));
  expect(fetch).not.toHaveBeenCalled();
  const user = userEvent.setup();
  await user.selectOptions(screen.getByTestId("metric-why-period"), "quarter");
  await user.selectOptions(screen.getByTestId("metric-why-compare"), "the same quarter a year earlier");
  await user.click(screen.getByTestId("metric-why-ask"));
  const result = await screen.findByTestId("metric-why-result");
  expect(result).toHaveTextContent("-55 EUR (-30.6%): 125 EUR from 2026-11-01 to 2026-11-30, and 180 EUR from 2026-10-01 to 2026-10-31.");
  const rows = within(screen.getByTestId("metric-why-country")).getAllByRole("row");
  expect(rows.map((r) => r.textContent)).toEqual(["countryBeforeAfterChange", "SE10040-60 (-60%)", "none–5+5", "7 others0"]);
  expect(result).not.toHaveTextContent("do not add up");
  expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body))).toEqual({ period: "quarter", compare: "year_before" });
});

it("says why there is no answer", async () => {
  show(new Response(JSON.stringify({ detail: "revenue has no rows from 2026-11-01" }), { status: 400 }));
  await userEvent.click(screen.getByTestId("metric-why-ask"));
  expect(await screen.findByText(/has no rows from 2026-11-01/)).toBeInTheDocument();
});

it("names a single day once", () => {
  expect(dates({ since: "2026-02-28", until: "2026-03-01" })).toBe("2026-02-28");
});
