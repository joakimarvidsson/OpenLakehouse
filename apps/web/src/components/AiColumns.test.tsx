import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import type { TableDetail } from "../api/types";
import { EnvironmentProvider } from "../lib/environment";
import { AiColumnsDialog } from "./AiColumns";

afterEach(() => vi.unstubAllGlobals());

const TABLE = {
  namespace: "slv_shop",
  name: "reviews",
  schema: [
    { id: 1, name: "score", type: "double" },
    { id: 2, name: "city", type: "string" },
    { id: 3, name: "review_id", type: "long" },
    { id: 4, name: "review", type: "string" },
  ],
} as unknown as TableDetail;

function setup() {
  const calls: { url: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method !== "POST") return new Response("[]");
      calls.push({ url: url.split("?")[0]!, body: JSON.parse(String(init.body)) as Record<string, unknown> });
      if (url.includes("preview"))
        return new Response(
          JSON.stringify({
            fields: ["label"],
            rows: [
              { key: 1, input: { review: "Leaks" }, output: { label: "bad", ai_error: null } },
              { key: 2, input: { review: "Hm" }, output: { label: null, ai_error: "not one of the labels" } },
            ],
          }),
        );
      return new Response(JSON.stringify({ id: "run-1" }));
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <EnvironmentProvider>
        <MemoryRouter>
          <Routes>
            <Route path="/" element={<AiColumnsDialog t={TABLE} open onClose={vi.fn()} />} />
            <Route path="/pipelines/runs/:id" element={<p>Run page</p>} />
          </Routes>
        </MemoryRouter>
      </EnvironmentProvider>
    </QueryClientProvider>,
  );
  return { calls, user: userEvent.setup() };
}

const PARAMS = {
  source: "slv_shop.reviews",
  key: "review_id",
  columns: "review",
  task: "classify",
  options: "good, bad",
  instruction: "",
  output: "slv_shop.reviews_ai",
  max_rows: 100,
};

it("tries a few rows, then runs and follows the table", async () => {
  const { calls, user } = setup();
  expect(screen.getByTestId("ai-columns-key")).toHaveValue("review_id"); // an id, not the first column
  expect(screen.getByTestId("ai-columns-run")).toBeDisabled();
  await user.click(screen.getByRole("checkbox", { name: "review" }));
  await user.type(screen.getByTestId("ai-columns-options"), "good, bad");
  await user.click(screen.getByTestId("ai-columns-preview"));
  expect(await screen.findByTestId("ai-columns-result")).toHaveTextContent("Leaksbad");
  expect(screen.getByText("not one of the labels")).toBeInTheDocument();
  expect(calls).toEqual([{ url: "/api/assistant/ai-columns/preview", body: { params: PARAMS, environment: "prod" } }]);

  await user.click(screen.getByTestId("ai-columns-follow"));
  await user.click(screen.getByTestId("ai-columns-run"));
  expect(await screen.findByText("Run page")).toBeInTheDocument();
  expect(calls[1]).toMatchObject({ url: "/api/schedules", body: { pipeline: "ai_columns", watch_tables: ["slv_shop.reviews"], params: PARAMS } });
  expect(calls[2]).toMatchObject({ url: "/api/pipelines/ai_columns/runs", body: { params: PARAMS } });
});

it("forgets what was tried when the question changes", async () => {
  const { user } = setup();
  await user.click(screen.getByRole("checkbox", { name: "review" }));
  await user.selectOptions(screen.getByTestId("ai-columns-task"), "write");
  expect(screen.queryByTestId("ai-columns-options")).not.toBeInTheDocument();
  await user.type(screen.getByTestId("ai-columns-instruction"), "Shorten it");
  await user.click(screen.getByTestId("ai-columns-preview"));
  expect(await screen.findByTestId("ai-columns-result")).toBeInTheDocument();
  await user.type(screen.getByTestId("ai-columns-instruction"), "!");
  expect(screen.queryByTestId("ai-columns-result")).not.toBeInTheDocument();
});

it("makes a table searchable with nothing more to fill in", async () => {
  const { calls, user } = setup();
  await user.click(screen.getByRole("checkbox", { name: "review" }));
  await user.selectOptions(screen.getByTestId("ai-columns-task"), "embed");
  expect(screen.getByTestId("ai-columns-preview")).toBeDisabled();
  expect(screen.queryByTestId("ai-columns-output")).not.toBeInTheDocument();
  await user.click(screen.getByTestId("ai-columns-run"));
  expect(await screen.findByText("Run page")).toBeInTheDocument();
  expect(calls[0]!.body.params).toEqual({ ...PARAMS, task: "embed", options: "", output: "", max_rows: 5000 });
});
