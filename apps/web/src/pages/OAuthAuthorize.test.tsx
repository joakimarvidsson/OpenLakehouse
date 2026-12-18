import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";

vi.mock("../lib/auth", () => ({ useUser: () => ({ username: "ana", role: "analyst" }) }));
const goTo = vi.fn();
vi.mock("../lib/navigate", () => ({ goTo: (url: string) => goTo(url) }));

import OAuthAuthorizePage from "./OAuthAuthorize";

afterEach(() => {
  vi.unstubAllGlobals();
  goTo.mockReset();
});

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

const SEARCH =
  "?response_type=code&client_id=https%3A%2F%2Fagent.example.com%2Fclient.json&redirect_uri=http%3A%2F%2F127.0.0.1%3A5%2Fcb&state=s";
const VIEW = {
  client_id: "https://agent.example.com/client.json",
  client_name: "Example Agent",
  kind: "metadata",
  client_host: "agent.example.com",
  redirect_uri: "http://127.0.0.1:5/cb",
  redirect_host: "127.0.0.1",
  scope: "mcp",
  resource: "https://lake/api/mcp",
};

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[`/oauth/authorize${SEARCH}`]}>
        <OAuthAuthorizePage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("OAuth consent (MCP clients)", () => {
  it("shows who asks and where the answer goes, and sends the code only after Allow", async () => {
    const calls: { url: string; init?: RequestInit }[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init });
        if (init?.method === "POST") return json({ redirect: "http://127.0.0.1:5/cb?code=c1&state=s&iss=https%3A%2F%2Flake" });
        return json({ request: VIEW, error_redirect: null });
      }),
    );
    renderPage();
    expect(await screen.findByTestId("oauth-client-name")).toHaveTextContent("Example Agent");
    expect(screen.getByTestId("oauth-client-host")).toHaveTextContent("agent.example.com");
    expect(screen.getByTestId("oauth-redirect-host")).toHaveTextContent("127.0.0.1");
    expect(screen.getByTestId("oauth-details")).toHaveTextContent("run read-only SQL");
    expect(screen.queryByTestId("oauth-write")).not.toBeInTheDocument();
    expect(calls[0]!.url).toContain("/api/oauth/authorize?");
    expect(calls[0]!.url).toContain("client_id=https%3A%2F%2Fagent.example.com%2Fclient.json");
    expect(goTo).not.toHaveBeenCalled();
    await userEvent.click(screen.getByTestId("oauth-allow"));
    await waitFor(() => expect(goTo).toHaveBeenCalledWith("http://127.0.0.1:5/cb?code=c1&state=s&iss=https%3A%2F%2Flake"));
    const post = calls.find((c) => c.init?.method === "POST")!;
    expect(JSON.parse(String(post.init!.body))).toMatchObject({ approve: true, params: { state: "s", response_type: "code" } });
  });

  it("denies", async () => {
    const bodies: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) => {
        if (init?.method === "POST") {
          bodies.push(JSON.parse(String(init.body)));
          return json({ redirect: "http://127.0.0.1:5/cb?error=access_denied" });
        }
        return json({ request: { ...VIEW, kind: "registered", client_host: "", scope: "mcp mcp:write" }, error_redirect: null });
      }),
    );
    renderPage();
    expect(await screen.findByTestId("oauth-unverified")).toBeInTheDocument();
    expect(screen.getByTestId("oauth-write")).toHaveTextContent("Nothing changes until you approve");
    await userEvent.click(screen.getByTestId("oauth-deny"));
    await waitFor(() => expect(goTo).toHaveBeenCalledWith("http://127.0.0.1:5/cb?error=access_denied"));
    expect(bodies[0]).toMatchObject({ approve: false });
  });

  it("shows an error and never redirects when the client or redirect is not verified", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ detail: "redirect_uri is not registered for this client" }, 400)));
    renderPage();
    expect(await screen.findByTestId("oauth-error")).toHaveTextContent("redirect_uri is not registered");
    expect(screen.queryByTestId("oauth-allow")).not.toBeInTheDocument();
    expect(goTo).not.toHaveBeenCalled();
  });

  it("returns a fixable error to the client", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json({ request: null, error_redirect: "http://127.0.0.1:5/cb?error=invalid_scope" })));
    renderPage();
    await waitFor(() => expect(goTo).toHaveBeenCalledWith("http://127.0.0.1:5/cb?error=invalid_scope"));
  });
});
