import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { CreateNotebookForm } from "./Notebooks";

afterEach(() => vi.unstubAllGlobals());

function wrap(children: ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>{children}</MemoryRouter>
    </QueryClientProvider>,
  );
}

describe("CreateNotebookForm", () => {
  it("creates from the selected template under the project", async () => {
    const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
      if (url === "/api/notebook-templates")
        return new Response(
          JSON.stringify([
            { name: "gold-features", title: "Gold features", description: "" },
            { name: "blank", title: "Blank", description: "" },
          ]),
          { status: 200 },
        );
      return new Response(
        JSON.stringify({ project: "research lab", project_dir: "x", name: "gold", file: "x/gold.py", size: 1, modified: 0, init }),
        { status: 201 },
      );
    });
    vi.stubGlobal("fetch", fetchMock);
    const onCreated = vi.fn();
    wrap(<CreateNotebookForm project="research lab" onCreated={onCreated} />);
    const user = userEvent.setup();
    await waitFor(() => expect(screen.getByRole("option", { name: "Blank" })).toBeInTheDocument());
    await user.type(screen.getByTestId("notebook-name"), "gold");
    await user.selectOptions(screen.getByTestId("notebook-template"), "blank");
    await user.click(screen.getByTestId("notebook-create"));
    await waitFor(() => expect(onCreated).toHaveBeenCalled());
    const call = fetchMock.mock.calls.find(([u]) => u.startsWith("/api/notebooks/"))!;
    expect(call[0]).toBe("/api/notebooks/research%20lab");
    expect(JSON.parse(String(call[1]?.body))).toEqual({ name: "gold", template: "blank" });
  });

  it("rejects invalid names before calling the API", async () => {
    const fetchMock = vi.fn(async (_url: string, _init?: RequestInit) => new Response("[]", { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    wrap(<CreateNotebookForm project="p" />);
    const user = userEvent.setup();
    await user.type(screen.getByTestId("notebook-name"), "../evil");
    await user.click(screen.getByTestId("notebook-create"));
    expect(await screen.findByTestId("notebook-form-error")).toHaveTextContent("letters, digits");
    expect(fetchMock.mock.calls.some(([u]) => String(u).startsWith("/api/notebooks/"))).toBe(false);
  });
});
