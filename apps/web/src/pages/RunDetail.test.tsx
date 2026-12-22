import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import RunDetailPage, { Explanation } from "./RunDetail";

const role = vi.hoisted(() => ({ value: "engineer" }));
vi.mock("../lib/auth", async (original) => ({
  ...(await original<typeof import("../lib/auth")>()),
  useUser: () => ({ id: "u1", username: "u", role: role.value }),
}));

afterEach(() => vi.unstubAllGlobals());

const E = { text: "The source was down (503).", model: "bonsai-2:9b", same_as: null, created_at: "2026-12-22T07:01:00Z" };

describe("Explanation of a failed run", () => {
  it("names the model that wrote it and says that it can be wrong", () => {
    render(<Explanation e={E} />, { wrapper: MemoryRouter });
    expect(screen.getByTestId("run-explanation")).toHaveTextContent("The source was down (503).");
    expect(screen.getByText(/Written by bonsai-2:9b.*It can be wrong/)).toBeInTheDocument();
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
  });

  it("links to the run it was written for when the same error came back", () => {
    render(<Explanation e={{ ...E, same_as: "r0" }} />, { wrapper: MemoryRouter });
    expect(screen.getByRole("link", { name: "an earlier run" })).toHaveAttribute("href", "/pipelines/runs/r0");
  });
});

describe("A failed run", () => {
  async function show(pipeline: string, as: string) {
    role.value = as;
    const run = {
      id: "r1", pipeline, status: "failed", params: {}, triggered_by: "u", created_at: "2026-12-20T07:00:00Z",
      started_at: "2026-12-20T07:00:00Z", finished_at: "2026-12-20T07:01:00Z", error: "Binder Error: nation", steps: [],
    };
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) => {
        const body = url.startsWith("/api/pipelines/runs/r1") && !url.includes("/logs") ? run : [];
        return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
      }),
    );
    const { unmount } = render(
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter initialEntries={["/pipelines/runs/r1"]}>
          <Routes>
            <Route path="/pipelines/runs/:runId" element={<RunDetailPage />} />
          </Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId("run-explain")).toBeInTheDocument();
    const href = screen.queryByTestId("run-fix")?.getAttribute("href");
    unmount();
    return href && decodeURIComponent(href);
  }

  it("offers a fix only for SQL models and to people who can change them", async () => {
    expect(await show("sql_models", "engineer")).toContain("/assistant?q=Run r1 of sql_models failed.");
    expect(await show("sql_models", "analyst")).toBeFalsy();
    expect(await show("daily_orders", "engineer")).toBeFalsy();
  });
});
