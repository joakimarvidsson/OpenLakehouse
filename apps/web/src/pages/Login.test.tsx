import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { getToken, setToken } from "../api/client";
import { AuthProvider } from "../lib/auth";
import { ThemeProvider } from "../lib/theme";
import { LoginPage, readSsoFragment } from "./Login";

const ANALYST = { id: 7, username: "sso-analyst", display_name: "SSO Analyst", role: "analyst", disabled: false, created_at: "2026-12-14T00:00:00Z" };

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
}

function mockApi(sso: { enabled: boolean; name: string | null }) {
  const fetchMock = vi.fn(async (url: string) => {
    if (url.startsWith("/api/auth/oidc/config")) return json(sso);
    if (url.startsWith("/api/auth/me")) return json(ANALYST);
    return json({ detail: "unexpected" }, 404);
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

function renderLogin() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <ThemeProvider>
        <AuthProvider>
          <MemoryRouter initialEntries={["/login"]}>
            <Routes>
              <Route path="/login" element={<LoginPage />} />
              <Route path="/catalog" element={<div data-testid="landed">catalog</div>} />
              <Route path="/" element={<div data-testid="home">home</div>} />
            </Routes>
          </MemoryRouter>
        </AuthProvider>
      </ThemeProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
  setToken(null);
  window.history.replaceState(null, "", "/");
});

describe("readSsoFragment", () => {
  it("parses the callback's fragment", () => {
    expect(readSsoFragment("#sso_token=abc&next=%2Fcatalog")).toEqual({ token: "abc", error: null, next: "/catalog" });
    expect(readSsoFragment("#sso_error=Your%20account%20is%20disabled")).toEqual({
      token: null,
      error: "Your account is disabled",
      next: null,
    });
    expect(readSsoFragment("")).toEqual({ token: null, error: null, next: null });
  });
});

describe("LoginPage single sign-on", () => {
  it("offers the SSO button only when the workspace has it configured", async () => {
    mockApi({ enabled: true, name: "Keycloak" });
    renderLogin();
    const btn = await screen.findByTestId("login-sso");
    expect(btn).toHaveTextContent("Sign in with Keycloak");
    expect(btn).toHaveAttribute("href", "/api/auth/oidc/login?next=%2F");
  });

  it("shows no SSO button when it is not configured", async () => {
    const fetchMock = mockApi({ enabled: false, name: null });
    renderLogin();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByTestId("login-sso")).toBeNull();
    expect(screen.getByTestId("login-form")).toBeInTheDocument();
  });

  it("adopts the token from the callback, scrubs it from the URL and goes to next", async () => {
    mockApi({ enabled: true, name: "Keycloak" });
    window.history.replaceState(null, "", "/login#sso_token=tok-123&next=%2Fcatalog");
    renderLogin();
    expect(await screen.findByTestId("landed")).toBeInTheDocument();
    expect(getToken()).toBe("tok-123");
    expect(window.location.hash).toBe("");
  });

  it("shows the callback's error and scrubs it from the URL", async () => {
    mockApi({ enabled: true, name: "Keycloak" });
    window.history.replaceState(null, "", "/login#sso_error=Your%20account%20is%20disabled%20in%20this%20workspace");
    renderLogin();
    expect(await screen.findByTestId("login-error")).toHaveTextContent("Your account is disabled in this workspace");
    expect(window.location.hash).toBe("");
    expect(getToken()).toBeNull();
  });

  it("never follows an off-site next from the fragment", async () => {
    mockApi({ enabled: true, name: "Keycloak" });
    window.history.replaceState(null, "", "/login#sso_token=tok-9&next=%2F%2Fevil.example");
    renderLogin();
    expect(await screen.findByTestId("home")).toBeInTheDocument();
  });
});
