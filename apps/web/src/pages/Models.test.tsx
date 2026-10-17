import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MlModel } from "../api/types";

const role = vi.hoisted(() => ({ value: "engineer" }));
vi.mock("../lib/auth", () => ({
  useUser: () => ({ id: "u1", username: "u", role: role.value }),
  hasRole: (u: { role: string }, min: string) => {
    const order = ["viewer", "analyst", "engineer", "admin"];
    return order.indexOf(u.role) >= order.indexOf(min);
  },
}));

import ModelsPage from "./Models";

afterEach(() => {
  vi.unstubAllGlobals();
  role.value = "engineer";
});

const RUN_A = "a".repeat(32);
const RUN_B = "b".repeat(32);
const MODELS: MlModel[] = [
  {
    name: "markets_ret5d",
    description: null,
    created_at: 0,
    updated_at: 0,
    aliases: { challenger: "2" },
    tags: {},
    versions: [
      {
        version: 2,
        aliases: ["challenger"],
        status: "READY",
        run_id: RUN_B,
        created_at: Date.now(),
        description: null,
        tags: {},
        metrics: { test_ic_mean: 0.05, test_rmse: 0.2 },
        params: { model_family: "catboost", feature_snapshot_id: "77" },
        experiment_id: "1",
      },
      {
        version: 1,
        aliases: [],
        status: "READY",
        run_id: RUN_A,
        created_at: Date.now(),
        description: null,
        tags: {},
        metrics: { test_ic_mean: 0.12, test_rmse: 0.1 },
        params: { model_family: "lightgbm", feature_snapshot_id: "77" },
        experiment_id: "1",
      },
    ],
  },
];

function setup() {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/ml/status")
      return Response.json({ configured: true, reachable: true, version: "3.17.1", error: null, ui_path: "/mlflow/", public_url: null, public_port: 8083, can_promote: true });
    if (url === "/api/ml/models") return Response.json(MODELS);
    if (url.startsWith("/api/ml/runs/compare"))
      return Response.json({
        runs: [
          { run_id: RUN_B, metrics: { test_ic_mean: 0.05, test_rmse: 0.2 }, params: { model_family: "catboost" } },
          { run_id: RUN_A, metrics: { test_ic_mean: 0.12, test_rmse: 0.1 }, params: { model_family: "lightgbm" } },
        ],
        metrics: ["test_ic_mean", "test_rmse"],
        params: ["model_family"],
        differing_params: ["model_family"],
      });
    if (url.endsWith("/promote")) return Response.json({ name: "markets_ret5d", alias: "champion", version: 1, previous_version: null, init });
    return new Response("not found", { status: 404 });
  });
  vi.stubGlobal("fetch", fetchMock);
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <ModelsPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return fetchMock;
}

describe("ModelsPage", () => {
  it("lists versions with aliases and metrics, compares and promotes", async () => {
    const fetchMock = setup();
    const user = userEvent.setup();
    const rows = await screen.findAllByTestId("model-row");
    expect(rows).toHaveLength(2);
    expect(rows[0]).toHaveAttribute("data-version", "2");
    expect(within(rows[0]!).getByTestId("model-alias")).toHaveTextContent("@challenger");
    expect(rows[1]).toHaveTextContent("0.1200");

    for (const box of screen.getAllByTestId("model-compare-select")) await user.click(box);
    const cmp = await screen.findByTestId("runs-compare");
    expect(within(cmp).getAllByText("markets_ret5d v1").length).toBeGreaterThan(0);
    const icRow = cmp.querySelector('tr[data-metric="test_ic_mean"]')!;
    expect(icRow.querySelector("strong")).toHaveTextContent("0.1200"); // best IC highlighted
    expect(screen.getByTestId("runs-compare-params")).toHaveTextContent("lightgbm");

    vi.stubGlobal("confirm", () => true);
    const promote = within(rows[1]!).getByTestId("model-promote");
    await user.click(promote);
    await waitFor(() => expect(fetchMock.mock.calls.some(([u]) => String(u).endsWith("/promote"))).toBe(true));
    const call = fetchMock.mock.calls.find(([u]) => String(u).endsWith("/promote"))!;
    expect(call[0]).toBe("/api/ml/models/markets_ret5d/promote");
    expect(JSON.parse(String(call[1]?.body))).toEqual({ version: 1, alias: "champion" });
  });

  it("hides promotion from viewers", async () => {
    role.value = "viewer";
    setup();
    await screen.findAllByTestId("model-row");
    expect(screen.queryByTestId("model-promote")).toBeNull();
  });
});
