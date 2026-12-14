import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { EnvironmentField } from "../components/EnvironmentField";
import { EnvironmentSelector } from "../components/Shell";
import { EnvironmentProvider, envQuery, useCatalogEnv } from "../lib/environment";
import { PromoteDialog } from "./DataExplorer";

const role = vi.hoisted(() => ({ value: "engineer" }));
vi.mock("../lib/auth", () => ({
  useUser: () => ({ id: "u1", username: "u", role: role.value }),
  useAuth: () => ({ logout: () => {} }),
  hasRole: (u: { role: string }, min: string) => {
    const order = ["viewer", "analyst", "engineer", "admin"];
    return order.indexOf(u.role) >= order.indexOf(min);
  },
}));

const ENVS = [
  { name: "prod", catalog: "lakehouse", default: true, promote_requires: "admin" },
  { name: "dev", catalog: "lakehouse_dev", default: false, promote_requires: "engineer" },
  { name: "test", catalog: "lakehouse_test", default: false, promote_requires: "engineer" },
];

function json(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

function wrap(ui: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <EnvironmentProvider>{ui}</EnvironmentProvider>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

function Current() {
  return <span data-testid="current-env">{useCatalogEnv().env}</span>;
}

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
  role.value = "engineer";
});

describe("envQuery", () => {
  it("omits prod so existing URLs are unchanged", () => {
    expect(envQuery("prod")).toBeUndefined();
    expect(envQuery(undefined)).toBeUndefined();
    expect(envQuery("dev")).toBe("dev");
  });
});

describe("EnvironmentSelector", () => {
  it("switches and remembers the catalog environment", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(ENVS)));
    wrap(
      <>
        <EnvironmentSelector />
        <Current />
      </>,
    );
    const select = await screen.findByTestId("env-selector");
    expect(screen.getByTestId("current-env")).toHaveTextContent("prod");
    await userEvent.setup().selectOptions(select, "dev");
    expect(screen.getByTestId("current-env")).toHaveTextContent("dev");
    expect(localStorage.getItem("olh.environment")).toBe("dev");
    expect(select.closest("label")).toHaveClass("env-nonprod");
  });

  it("is hidden when only prod is configured", async () => {
    const fetchMock = vi.fn(async () => json([ENVS[0]]));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<EnvironmentSelector />);
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByTestId("env-selector")).toBeNull();
  });
});

describe("PromoteDialog", () => {
  it("promotes from the current environment and reports the result", async () => {
    localStorage.setItem("olh.environment", "dev");
    const fetchMock = vi.fn(async (url: string, _init?: RequestInit) => {
      if (url.endsWith("/catalog/environments")) return json(ENVS);
      return json({
        table: "slv_t.prices",
        from_environment: "dev",
        to_environment: "test",
        source_snapshot_id: "1",
        snapshot_id: "2",
        rows: 42,
        created: true,
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    wrap(<PromoteDialog ns="slv_t" table="prices" open onClose={() => {}} />);
    const target = await screen.findByTestId("promote-target");
    await waitFor(() => expect(target.querySelectorAll("option")).toHaveLength(2));
    // engineers cannot promote into prod
    expect(screen.getByTestId("promote-confirm")).toBeDisabled();
    expect(screen.getByText(/requires the admin role/)).toBeInTheDocument();
    const user = userEvent.setup();
    await user.selectOptions(target, "test");
    await user.click(screen.getByTestId("promote-confirm"));
    expect(await screen.findByTestId("promote-result")).toHaveTextContent("Promoted 42 rows to test (new table)");
    const [url, init] = fetchMock.mock.calls.at(-1)!;
    expect(url).toContain("/catalog/promote");
    expect(JSON.parse(String(init?.body))).toEqual({
      namespace: "slv_t",
      table: "prices",
      from_environment: "dev",
      to_environment: "test",
    });
  });

  it("lets admins promote into prod", async () => {
    role.value = "admin";
    localStorage.setItem("olh.environment", "dev");
    vi.stubGlobal("fetch", vi.fn(async () => json(ENVS)));
    wrap(<PromoteDialog ns="slv_t" table="prices" open onClose={() => {}} />);
    await waitFor(() => expect(screen.getByTestId("promote-confirm")).toBeEnabled());
    expect(screen.getByTestId("promote-confirm")).toHaveTextContent("Promote to prod");
  });
});

describe("EnvironmentField", () => {
  it("lists environments and reports the choice", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(ENVS)));
    const onChange = vi.fn();
    wrap(<EnvironmentField value="prod" onChange={onChange} testId="env-field" />);
    const select = await screen.findByTestId("env-field");
    expect(select.querySelectorAll("option")[0]).toHaveTextContent("prod (default)");
    await userEvent.setup().selectOptions(select, "dev");
    expect(onChange).toHaveBeenCalledWith("dev");
  });
});
