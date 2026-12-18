import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConnectedAppsTab, claudeMcpOAuthCommand } from "./ConnectedApps";

afterEach(() => vi.unstubAllGlobals());

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const GRANT = {
  id: "g1",
  client_id: "https://agent.example.com/client.json",
  client_name: "Example Agent",
  scope: "mcp",
  created_at: "2026-12-18T10:00:00Z",
  last_used_at: null,
};

describe("Connected apps", () => {
  it("builds a token-free Claude Code command", () => {
    expect(claudeMcpOAuthCommand("https://lake.example:8444")).toBe(
      "claude mcp add --transport http openlakehouse https://lake.example:8444/api/mcp",
    );
  });

  it("lists connected apps and disconnects one", async () => {
    let grants = [GRANT];
    const deleted: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        if (init?.method === "DELETE") {
          deleted.push(url);
          grants = [];
          return new Response(null, { status: 204 });
        }
        return json(grants);
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <ConnectedAppsTab />
      </QueryClientProvider>,
    );
    expect(await screen.findByTestId("app-row-g1")).toHaveTextContent("Example Agent");
    expect(screen.getByTestId("mcp-oauth-command")).toHaveTextContent("claude mcp add --transport http openlakehouse");
    await userEvent.click(screen.getByTestId("app-revoke-g1"));
    await waitFor(() => expect(deleted[0]).toContain("/api/oauth/grants/g1"));
    expect(await screen.findByText("No connected apps")).toBeInTheDocument();
  });
});
