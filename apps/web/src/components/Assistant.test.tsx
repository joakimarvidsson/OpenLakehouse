import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AssistantPanel } from "./Assistant";

afterEach(() => vi.unstubAllGlobals());

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const STATUS = {
  configured: true,
  model: "qwen2.5-coder:7b",
  endpoint_host: "ollama",
  executes_sql: false,
  sends: "your question and the schemas (names and types) of tables you can read; never table rows",
};

function renderPanel(props: Partial<Parameters<typeof AssistantPanel>[0]> = {}) {
  const onUse = vi.fn();
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <AssistantPanel engine="duckdb" canUse getSql={() => "SELECT 1 FROM lakehouse.gld_a.t"} onUse={onUse} {...props} />
    </QueryClientProvider>,
  );
  return { onUse };
}

describe("Assistant panel", () => {
  it("explains how to enable it when it is not configured", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ ...STATUS, configured: false, model: null })));
    renderPanel();
    expect(await screen.findByText("Assistant not configured")).toBeInTheDocument();
    expect(screen.getByText("./olh assistant enable")).toBeInTheDocument();
  });

  it("suggests SQL, marks it checked, and puts it in the editor only when asked; it never runs it", async () => {
    const calls: string[] = [];
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      calls.push(url);
      if (url === "/api/assistant/status") return json(STATUS);
      if (url === "/api/assistant/sql") {
        expect(JSON.parse(String(init?.body))).toEqual({ question: "average close per symbol", engine: "duckdb" });
        return json({
          sql: "SELECT symbol, avg(close) FROM lakehouse.gld_markets.fct_daily_features GROUP BY 1",
          explanation: "Average close per symbol.",
          valid: true,
          error: null,
          tables: ["lakehouse.gld_markets.fct_daily_features"],
          engine: "duckdb",
          model: "glm-5.3:free",
          provider: "openrouter",
          attempts: 1,
        });
      }
      return json({ detail: "unexpected" }, 500);
    });
    vi.stubGlobal("fetch", fetchMock);
    const { onUse } = renderPanel();
    await userEvent.type(await screen.findByTestId("assistant-question"), "average close per symbol");
    await userEvent.click(screen.getByTestId("assistant-suggest"));
    expect(await screen.findByTestId("assistant-sql")).toHaveTextContent("GROUP BY 1");
    expect(screen.getByTestId("assistant-valid")).toHaveTextContent("checked");
    expect(screen.getByText("Average close per symbol.")).toBeInTheDocument();
    expect(screen.getByText(/never table rows to qwen2.5-coder:7b \(ollama\)/)).toBeInTheDocument();
    // A cloud fallback that answered is named, so the user knows the schemas left the host.
    expect(screen.getByText(/Suggested by glm-5.3:free via openrouter\./)).toBeInTheDocument();
    expect(onUse).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("assistant-use"));
    expect(onUse).toHaveBeenCalledWith("SELECT symbol, avg(close) FROM lakehouse.gld_markets.fct_daily_features GROUP BY 1");
    expect(calls.some((u) => u.startsWith("/api/sql/"))).toBe(false);
  });

  it("flags a suggestion that failed the checks and shows why", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string) =>
        url === "/api/assistant/status"
          ? json(STATUS)
          : json({ sql: "SELECT * FROM lakehouse.gld_hr.salaries", explanation: "", valid: false, error: "Unknown or unqualified tables: lakehouse.gld_hr.salaries", tables: [], engine: "duckdb", model: "m", attempts: 2 }),
      ),
    );
    renderPanel();
    await userEvent.type(await screen.findByTestId("assistant-question"), "salaries");
    await userEvent.click(screen.getByTestId("assistant-suggest"));
    expect(await screen.findByTestId("assistant-valid")).toHaveTextContent("needs review");
    expect(screen.getByText(/Unknown or unqualified tables/)).toBeInTheDocument();
  });

  it("explains the editor query", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/assistant/status") return json(STATUS);
      expect(url).toBe("/api/assistant/explain");
      expect(JSON.parse(String(init?.body))).toEqual({ sql: "SELECT 1 FROM lakehouse.gld_a.t", engine: "duckdb" });
      return json({ explanation: "Returns one row per row of t.", model: "m" });
    });
    vi.stubGlobal("fetch", fetchMock);
    renderPanel();
    await userEvent.click(await screen.findByTestId("assistant-explain"));
    await waitFor(() => expect(screen.getByTestId("assistant-explanation")).toHaveTextContent("Returns one row per row of t."));
  });

  it("requires the analyst role", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(STATUS)));
    renderPanel({ canUse: false });
    expect(await screen.findByText(/analyst role or higher/)).toBeInTheDocument();
    expect(screen.queryByTestId("assistant-question")).toBeNull();
  });
});
