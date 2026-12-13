import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/auth", () => ({
  useUser: () => ({ id: "u1", username: "eng", role: "engineer" }),
  hasRole: (u: { role: string }, min: string) => {
    const order = ["viewer", "analyst", "engineer", "admin"];
    return order.indexOf(u.role) >= order.indexOf(min);
  },
}));

import { ApiTokensTab, claudeMcpCommand, mcpUrl } from "./ApiTokens";

const SECRET = "olh_0123456789abcdef_" + "s".repeat(43);  // pragma: allowlist secret (fake token for the test)
const account = { id: "sa1", name: "claude-assistant", description: "", owner: "eng", created_at: "2026-12-04T00:00:00Z", disabled: false };
const token = {
  id: "0123456789abcdef",
  name: "mcp",
  role: "analyst",
  service_account: "claude-assistant",
  service_account_id: "sa1",
  created_by: "eng",
  created_at: "2026-12-04T00:00:00Z",
  expires_at: "2027-03-04T00:00:00Z",
  revoked_at: null,
  last_used_at: null,
  status: "active",
};

afterEach(() => vi.unstubAllGlobals());

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

describe("API tokens", () => {
  it("builds the MCP endpoint and Claude Code command from the workspace origin", () => {
    expect(mcpUrl("https://lake.example:8444")).toBe("https://lake.example:8444/api/mcp");
    expect(claudeMcpCommand("olh_x", "https://h")).toBe(
      'claude mcp add --transport http openlakehouse https://h/api/mcp --header "Authorization: Bearer olh_x"',
    );
  });

  it("creates a token, shows the secret once with the MCP command, and hides it on dismiss", async () => {
    let tokens: unknown[] = [];
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/service-accounts") return json([account]);
      if (url === "/api/tokens") return json(tokens);
      if (url === "/api/service-accounts/sa1/tokens" && init?.method === "POST") {
        tokens = [token];
        return json({ ...token, token: SECRET }, 201);
      }
      return json({ detail: "unexpected" }, 500);
    });
    vi.stubGlobal("fetch", fetchMock);
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const { container } = render(
      <QueryClientProvider client={qc}>
        <ApiTokensTab />
      </QueryClientProvider>,
    );
    const user = userEvent.setup();
    await screen.findByTestId("create-token-form");
    // roles above the user's own are not offered
    const roles = [...(screen.getByTestId("token-role") as HTMLSelectElement).options].map((o) => o.value);
    expect(roles).toEqual(["viewer", "analyst", "engineer"]);
    await user.type(screen.getByTestId("token-name"), "mcp");
    await user.click(screen.getByTestId("token-create"));

    expect(await screen.findByTestId("token-secret")).toHaveTextContent(SECRET);
    expect(screen.getByTestId("token-mcp-command")).toHaveTextContent(`Bearer ${SECRET}`);
    const post = fetchMock.mock.calls.find(([u, i]) => u === "/api/service-accounts/sa1/tokens" && i?.method === "POST")!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ name: "mcp", role: "analyst", expires_in_days: 90 });
    await screen.findByTestId("token-row-0123456789abcdef");

    await user.click(screen.getByTestId("token-dismiss"));
    await waitFor(() => expect(container.innerHTML).not.toContain(SECRET));
    // the listed token never carries the secret
    expect(screen.getByTestId("tokens-table")).not.toHaveTextContent("sssss");
  });
});
