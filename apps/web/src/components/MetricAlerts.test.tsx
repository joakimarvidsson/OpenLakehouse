import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Metric, MetricAlert } from "../api/types";
import { describeAlert, describeResult, HomeAlerts, MetricAlerts } from "./MetricAlerts";

afterEach(() => vi.unstubAllGlobals());

const ALERT: MetricAlert = {
  id: "a1",
  metric: "revenue",
  measure: "value",
  period: "month",
  op: "below",
  threshold: 30,
  filters: [],
  cron: "0 7 * * *",
  timezone: "UTC",
  unit: "EUR",
  enabled: true,
  next_check_at: "2026-12-27T07:00:00Z",
  checked_at: "2026-12-26T07:00:00Z",
  state: "alert",
  state_since: "2026-12-26T07:00:00Z",
  value: 25,
  compared: 25,
  error: null,
};
const METRIC = { name: "revenue", time_column: "day", dimensions: [], unit: "EUR" } as unknown as Metric;

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>,
  );
}

function stub(alerts: MetricAlert[]) {
  const posted: { url: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method !== "POST") return new Response(JSON.stringify(alerts));
      posted.push({ url, body: JSON.parse(String(init.body ?? "{}")) as Record<string, unknown> });
      return new Response(JSON.stringify(ALERT), { status: 201 });
    }),
  );
  return posted;
}

describe("alerts in words", () => {
  it("says what is watched", () => {
    expect(describeAlert(ALERT)).toBe("revenue of the last month is below 30 EUR");
    const change = { ...ALERT, measure: "change_pct" as const, threshold: -10, filters: [{ column: "country", op: "=", value: "NO" }] };
    expect(describeAlert(change)).toBe("revenue of the last month where country = NO fell by more than 10% from the month before");
  });

  it("says what was found", () => {
    expect(describeResult(ALERT)).toBe("Now 25 EUR");
    expect(describeResult({ ...ALERT, measure: "change_pct", compared: 150 })).toBe("Now 25 EUR (+150%)");
    expect(describeResult({ ...ALERT, state: "no_data", value: null, compared: null })).toBe("No data for this period");
    expect(describeResult({ ...ALERT, state: "error", error: "gone" })).toBe("Could not check: gone");
  });
});

describe("HomeAlerts", () => {
  it("shows what is over a limit, with a question for the assistant", async () => {
    stub([ALERT, { ...ALERT, id: "a2", state: "ok" }, { ...ALERT, id: "a3", enabled: false }]);
    wrap(<HomeAlerts />);
    expect(await screen.findAllByTestId("home-alert")).toHaveLength(1);
    const ask = screen.getByRole("link", { name: "Ask the assistant why" }).getAttribute("href")!;
    expect(decodeURIComponent(ask)).toContain("/assistant?q=The metric revenue reached a limit I set: revenue of the last month is below 30 EUR");
  });

  it("says which groups made the difference", async () => {
    const rows = [
      { value: "SE", before: 100, after: 40, change: -60, change_pct: -60 },
      { value: null, before: null, after: 5, change: 5, change_pct: null },
    ];
    stub([{ ...ALERT, period: "month", state: "alert", why: { by: "country", change: -55, change_pct: -55, rows } }]);
    wrap(<HomeAlerts />);
    expect(await screen.findByText("Since the month before, by country: SE -60 (-60%), none +5")).toBeInTheDocument();
  });

  it("is not there without any", async () => {
    stub([{ ...ALERT, state: "ok" }]);
    const { container } = wrap(<HomeAlerts />);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});

describe("MetricAlerts", () => {
  it("adds a limit on the change, which needs a period", async () => {
    const posted = stub([ALERT, { ...ALERT, id: "other", metric: "costs" }]);
    wrap(<MetricAlerts metric={METRIC} />);
    expect(await screen.findAllByTestId("metric-alert")).toHaveLength(1);
    const user = userEvent.setup();
    await user.selectOptions(screen.getByTestId("metric-alert-measure"), "change_pct");
    expect(screen.getByTestId("metric-alert-period")).toHaveValue("week");
    await user.type(screen.getByTestId("metric-alert-limit"), "-10");
    await user.click(screen.getByTestId("metric-alert-create"));
    await waitFor(() => expect(posted).toHaveLength(1));
    expect(posted[0]).toMatchObject({
      url: "/api/metric-alerts",
      body: { metric: "revenue", measure: "change_pct", period: "week", op: "below", threshold: -10, cron: "0 7 * * *" },
    });
    await user.click(screen.getByRole("button", { name: "Check now" }));
    await waitFor(() => expect(posted[1]?.url).toBe("/api/metric-alerts/a1/check"));
  });

  it("needs no limit to look for something unusual", async () => {
    const usual = { low: 160, high: 200, periods: 12 };
    const found = { ...ALERT, measure: "unusual" as const, period: "month" as const, state: "alert" as const, value: 125, usual };
    const posted = stub([found]);
    wrap(<MetricAlerts metric={METRIC} />);
    expect(await screen.findByTestId("metric-alert")).toHaveTextContent("Alert: revenue of the last month is unusual");
    expect(screen.getByTestId("metric-alert")).toHaveTextContent("Now 125 EUR, usually 160 to 200");
    const user = userEvent.setup();
    await user.selectOptions(screen.getByTestId("metric-alert-period"), "year");
    await user.selectOptions(screen.getByTestId("metric-alert-measure"), "unusual");
    expect(screen.getByTestId("metric-alert-period")).toHaveValue("month"); // years have too little history
    expect(screen.queryByTestId("metric-alert-limit")).toBeNull();
    await user.click(screen.getByTestId("metric-alert-create"));
    await waitFor(() => expect(posted[0]?.body).toMatchObject({ measure: "unusual", period: "month", op: "above", threshold: 3 }));
  });

  it("sends an alert on only when its owner wants that, and says where to", async () => {
    const sent: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "PATCH") sent.push([url, JSON.parse(String(init.body))]);
        return new Response(JSON.stringify(url.endsWith("/for-alerts") ? ["Data team"] : init?.method === "PATCH" ? ALERT : [ALERT]));
      }),
    );
    wrap(<MetricAlerts metric={METRIC} />);
    const box = await screen.findByLabelText("Also tell Data team");
    expect(box).not.toBeChecked();
    await userEvent.click(box);
    await waitFor(() => expect(sent).toEqual([["/api/metric-alerts/a1", { tell: true }]]));
  });

  it("does not ask for a period without a time column", () => {
    stub([]);
    wrap(<MetricAlerts metric={{ ...METRIC, time_column: null }} />);
    expect(screen.queryByTestId("metric-alert-measure")).toBeNull();
  });
});
