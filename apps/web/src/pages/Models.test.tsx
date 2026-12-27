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

import { comparedFamilies, higherIsBetter, lastCheck, mainColumns, shownMetrics } from "../lib/ml";
import ModelsPage, { buildPredictRequest, computeLine, PredictPanel } from "./Models";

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

function setup(models: unknown = MODELS) {
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/api/ml/status")
      return Response.json({ configured: true, reachable: true, version: "3.17.1", error: null, ui_path: "/mlflow/", public_url: null, public_port: 8083, can_promote: true });
    if (url === "/api/ml/models") return Response.json(models);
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


describe("models that answer yes or no", () => {
  it("shows their metrics and the column that gives the answer away", async () => {
    role.value = "engineer";
    const [m] = MODELS;
    const v = {
      ...m!.versions[0]!,
      metrics: { test_auc: 0.965, test_top10_capture: 0.826 },
      tags: { "olh.gives_answer_away": "term_months", "olh.main_columns": '{"term_months": 0.945, "jobs": 0.012}' },
    };
    setup([{ ...m, name: "loan_fails", versions: [v] }]);
    const row = await screen.findByTestId("model-row");
    expect(row).toHaveTextContent("0.9650");
    expect(within(row).getByTestId("model-giveaway")).toHaveTextContent("check term_months");
    expect(within(row).getByTitle("Rests on term_months 95%, jobs 1%")).toBeInTheDocument();
    const head = screen.getByTestId("models-table");
    expect(head).toHaveTextContent("Yes in top 10%");
    expect(head).not.toHaveTextContent("RMSE");
  });
  it("says how the model does on new rows", async () => {
    role.value = "viewer";
    const [m] = MODELS;
    const check = JSON.stringify({ status: "worse", advice: "Train it again." });
    setup([{ ...m!, versions: [{ ...m!.versions[0]!, tags: { "olh.check": check } }] }]);
    const chip = await screen.findByTestId("model-check");
    expect(chip).toHaveTextContent("worse");
    expect(chip).toHaveClass("chip-warn");
    expect(chip.title).toBe("Last check on new rows: Train it again.");
    expect(lastCheck('{"status": "fine", "advice": ""}')?.good).toBe(true);
    expect(lastCheck("x")).toBeNull();
  });
  it("says what the family was compared with", async () => {
    role.value = "viewer";
    const [m] = MODELS;
    const scores = '{"measure": "log_loss", "scores": {"tabicl": 0.22504, "lightgbm": 0.2396, "average": 0.252}}';
    const versions = [{ ...m!.versions[0]!, tags: { "olh.compared": scores } }];
    setup([{ ...m!, versions }]);
    const chip = await screen.findByTestId("model-compared");
    expect(chip).toHaveTextContent("best of 2");
    expect(chip.title).toBe(
      "Compared on later training rows: tabicl 0.225, lightgbm 0.24, average 0.252 (log loss, lower is better)",
    );
    expect(comparedFamilies("{")).toBeNull();
  });
  it("shows both kinds side by side and knows what is better", () => {
    const of = (metrics: Record<string, number>) => ({ versions: [{ ...MODELS[0]!.versions[0]!, metrics }] }) as never;
    expect(shownMetrics([of({ test_auc: 0.7 }), of({ test_rmse: 1 })]).map((x) => x.key)).toContain("test_rmse");
    expect(shownMetrics([]).map((x) => x.key)).not.toContain("test_auc");
    expect(higherIsBetter("test_auc")).toBe(true);
    expect(higherIsBetter("test_brier")).toBe(false);
    expect(mainColumns("not json")).toBe("");
  });
});

describe("computeLine", () => {
  it("says whether training can use a GPU", () => {
    expect(computeLine({ torch: "2.15.0", cuda_available: true, cuda_version: "12.8", devices: ["NVIDIA L4"] })).toBe(
      "Training can use 1 GPU (NVIDIA L4; CUDA 12.8, PyTorch 2.15.0).",
    );
    expect(computeLine({ torch: "2.15.0+cpu", cuda_available: false, cuda_version: null, devices: [] })).toContain(
      "Training runs on CPU (PyTorch 2.15.0+cpu; no CUDA GPU visible)",
    );
    expect(computeLine({ torch: null, cuda_available: false, cuda_version: null, devices: [] })).toContain("not installed");
  });
});

describe("buildPredictRequest", () => {
  const base = { target: "champion", mode: "lookup" as const, entities: "AAA, BBB  CCC", asOf: "", instances: "" };
  it("builds alias, version and lookup requests", () => {
    expect(buildPredictRequest(base)).toEqual({ alias: "champion", lookup: { entities: ["AAA", "BBB", "CCC"] } });
    expect(buildPredictRequest({ ...base, target: "v3", asOf: "2024-03-01" })).toEqual({
      version: 3,
      lookup: { entities: ["AAA", "BBB", "CCC"], as_of: "2024-03-01" },
    });
    expect(buildPredictRequest({ ...base, target: "@challenger" })).toMatchObject({ alias: "challenger" });
  });
  it("builds instance requests and reports bad input", () => {
    const inst = { ...base, mode: "instances" as const };
    expect(buildPredictRequest({ ...inst, instances: '{"a": 1, "b": null}' })).toMatchObject({ instances: [{ a: 1, b: null }] });
    expect(buildPredictRequest({ ...inst, instances: "[1]" })).toMatch(/objects/);
    expect(buildPredictRequest({ ...inst, instances: "{" })).toMatch(/JSON/);
    expect(buildPredictRequest({ ...base, entities: " , " })).toMatch(/entity/);
    expect(buildPredictRequest({ ...base, target: "Not Valid" })).toMatch(/alias/);
  });
});

describe("PredictPanel", () => {
  it("posts a lookup and shows the predictions", async () => {
    const fetchMock = vi.fn(
      async (_url: string, _init?: RequestInit) =>
        new Response(
          JSON.stringify({
            version: 2,
            alias: "champion",
            run_id: RUN_B,
            features: ["ret_1d"],
            feature_table: "gld_markets.fct_daily_features",
            predictions: [{ symbol: "AAA", trade_date: "2024-03-01", prediction: 0.0123456789 }],
            inference_ms: 1.5,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
    );
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <PredictPanel models={MODELS} />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await user.type(screen.getByTestId("predict-entities"), "AAA");
    await user.click(screen.getByTestId("predict-run"));
    const rows = await screen.findAllByTestId("prediction-row");
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent("AAA");
    expect(rows[0]).toHaveTextContent("0.0123457");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toContain("/ml/models/markets_ret5d/predict");
    expect(JSON.parse(String(init?.body))).toEqual({ alias: "champion", lookup: { entities: ["AAA"] } });
  });
});
