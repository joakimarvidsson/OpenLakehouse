// A widget that was just added computes itself, also when "Refresh" was pressed before it was saved.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { beforeEach, expect, test, vi } from "vitest";
import { api } from "../api/endpoints";
import type { Dashboard, DashboardResults, DashboardWidget, WidgetResult } from "../api/types";
import DashboardsPage from "./Dashboards";

let role = "analyst";
vi.mock("../lib/auth", async (original) => ({ ...(await original<object>()), useUser: () => ({ username: "ann", role }) }));

const widget = (id: string, title: string) =>
  ({ id, title, chart: { type: "kpi", y: ["n"], aggregation: "none" }, position: { x: 0, y: 0, w: 3, h: 2 } }) as unknown as DashboardWidget;
const board = (...widgets: DashboardWidget[]) =>
  ({ id: "d1", name: "Sales", description: "", parameters: [], widgets, can_edit: true, created_by: "ann", last_refreshed_at: null }) as unknown as Dashboard;
const results = (...ids: string[]): DashboardResults => ({
  dashboard_id: "d1",
  params: {},
  last_refreshed_at: "2026-12-27T09:00:00Z",
  results: Object.fromEntries(
    ids.map((id) => [id, { widget_id: id, status: "ok", columns: [{ name: "n", type: "BIGINT" }], rows: [[1]], row_count: 1 } as unknown as WidgetResult]),
  ),
});

const show = () => {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/dashboards/d1"]}>
        <Routes>
          <Route path="/dashboards/:dashboardId" element={<DashboardsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
};

beforeEach(() => {
  vi.restoreAllMocks();
  role = "analyst";
});

test("a widget added while a refresh runs is computed after it", async () => {
  vi.spyOn(api, "dashboard").mockResolvedValue(board(widget("a", "Total")));
  vi.spyOn(api, "dashboardResults").mockResolvedValue(results("a"));
  let finish: (r: DashboardResults) => void = () => {};
  const refresh = vi
    .spyOn(api, "refreshDashboard")
    .mockImplementationOnce(() => new Promise((resolve) => (finish = resolve)))
    .mockResolvedValue(results("a", "b"));
  const qc = show();
  await waitFor(() => expect(screen.getAllByTestId("dashboard-chart")).toHaveLength(1));
  expect(refresh).not.toHaveBeenCalled();
  fireEvent.click(screen.getByTestId("dashboard-refresh"));
  await waitFor(() => expect(refresh).toHaveBeenCalledTimes(1));
  act(() => void qc.setQueryData(["dashboard", "d1"], board(widget("a", "Total"), widget("b", "By country"))));
  expect(await screen.findByText("Not refreshed yet.")).toBeInTheDocument();
  finish(results("a"));
  await waitFor(() => expect(screen.getAllByTestId("dashboard-chart")).toHaveLength(2));
  expect(refresh).toHaveBeenCalledTimes(2);
  expect(refresh).toHaveBeenLastCalledWith("d1", {}, false); // what has a result keeps it
});

test("a widget that gets no result is asked for once", async () => {
  vi.spyOn(api, "dashboard").mockResolvedValue(board(widget("a", "Total")));
  vi.spyOn(api, "dashboardResults").mockResolvedValue(results());
  const refresh = vi.spyOn(api, "refreshDashboard").mockRejectedValue(new Error("no"));
  show();
  expect(await screen.findByTestId("dashboard-refresh-error")).toBeInTheDocument();
  expect(refresh).toHaveBeenCalledTimes(1);
});

test("a viewer runs nothing", async () => {
  role = "viewer";
  vi.spyOn(api, "dashboard").mockResolvedValue(board(widget("a", "Total")));
  vi.spyOn(api, "dashboardResults").mockResolvedValue(results());
  const refresh = vi.spyOn(api, "refreshDashboard").mockResolvedValue(results("a"));
  show();
  expect(await screen.findByText("Not refreshed yet.")).toBeInTheDocument();
  expect(refresh).not.toHaveBeenCalled();
});
