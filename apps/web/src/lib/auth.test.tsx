import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { getToken, setToken } from "../api/client";
import { AuthProvider, useAuth } from "./auth";

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function Probe() {
  const { state, logout } = useAuth();
  return (
    <>
      <span data-testid="status">{state.status}</span>
      <button type="button" onClick={logout}>
        out
      </button>
    </>
  );
}

const ada = { id: "u1", username: "ada", display_name: "Ada", role: "analyst", auth_source: "oidc" };

afterEach(() => {
  vi.unstubAllGlobals();
  setToken(null);
});

describe("sign out (single logout)", () => {
  it.each([
    ["single sign-on user: goes on to the provider", "https://idp.test/logout?client_id=x", 1],
    ["local user: stays on the login page", null, 0],
  ])("%s", async (_name, endSession, redirects) => {
    setToken("t1");
    const calls: string[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push(`${init?.method ?? "GET"} ${url} ${new Headers(init?.headers).get("Authorization") ?? ""}`);
        if (url === "/api/auth/me") return json(ada);
        if (url === "/api/auth/logout") return json({ end_session_url: endSession });
        return new Response(null, { status: 204 });
      }),
    );
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign });
    render(
      <QueryClientProvider client={new QueryClient()}>
        <AuthProvider>
          <Probe />
        </AuthProvider>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("status").textContent).toBe("authenticated"));
    await userEvent.click(screen.getByText("out"));
    await waitFor(() => expect(screen.getByTestId("status").textContent).toBe("anonymous"));
    // The server-side sign-out is sent with the session token before it is forgotten.
    expect(calls).toContain("POST /api/auth/logout Bearer t1");
    expect(getToken()).toBeNull();
    expect(assign).toHaveBeenCalledTimes(redirects);
    if (endSession) expect(assign).toHaveBeenCalledWith(endSession);
  });
});
