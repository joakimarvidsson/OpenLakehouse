import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { RestrictedSchemas } from "./RestrictedSchemas";

afterEach(() => vi.unstubAllGlobals());

const HR = { id: "g1", name: "HR team", members: 2 };
const row = (name: string, enforced = true, people: string[] = [], groups: (typeof HR)[] = []) => ({ groups, people, name, reason: "Salaries", created_by: "root", created_at: "2026-12-25T10:00:00Z", enforced });

function show(canEdit: boolean, start: ReturnType<typeof row>[]) {
  let rows = start;
  const calls: [string, string, unknown][] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      if (method !== "GET") calls.push([method, url, init?.body ? JSON.parse(String(init.body)) : null]);
      const who = url.match(/people\/(\w+)/)?.[1];
      if (who) rows = [row("gld_hr", true, method === "PUT" ? [who] : [])];
      else if (url.includes("/groups/")) rows = [row("gld_hr", true, [], method === "PUT" ? [HR] : [])];
      else if (method === "PUT") rows = [...rows, row("gld_hr", false)];
      else if (method === "DELETE") rows = [];
      if (url.endsWith("/catalog/groups")) return new Response(JSON.stringify([HR]));
      if (url.includes("/users")) {
        const people = ["ann analyst", "vic viewer", "eve engineer"].map((x) => x.split(" "));
        return new Response(JSON.stringify(people.map(([username, role]) => ({ id: username, username, role, disabled: false }))));
      }
      const body = url.includes("/catalog/namespaces") ? [{ name: "gld_hr", layer: "gold", properties: {}, restricted: false }] : rows;
      return new Response(JSON.stringify(body), { status: 200, headers: { "Content-Type": "application/json" } });
    }),
  );
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={qc}>
      <RestrictedSchemas canEdit={canEdit} />
    </QueryClientProvider>,
  );
  return calls;
}

describe("Restricted schemas", () => {
  it("lets an admin restrict a schema and says when it is not in force yet", async () => {
    const calls = show(true, []);
    expect(await screen.findByText("No restricted schemas")).toBeInTheDocument();
    await userEvent.type(screen.getByTestId("restrict-name"), "gld_hr");
    await userEvent.type(screen.getByTestId("restrict-reason"), "Salaries");
    await userEvent.click(screen.getByTestId("restrict-submit"));
    expect(await screen.findByTestId("restricted-gld_hr")).toHaveTextContent("Not in force yet");
    expect(calls[0]![0]).toBe("PUT");
    expect(calls[0]![1]).toContain("/catalog/restricted-schemas/gld_hr");
    expect(calls[0]![2]).toEqual({ reason: "Salaries" });
  });

  it("asks before it lets everyone read a schema", async () => {
    const calls = show(true, [row("gld_hr")]);
    await userEvent.click(await screen.findByTestId("unrestrict-gld_hr"));
    expect(calls).toEqual([]);
    await userEvent.click(screen.getByTestId("unrestrict-confirm"));
    await waitFor(() => expect(calls[0]?.[0]).toBe("DELETE"));
    expect(await screen.findByText("No restricted schemas")).toBeInTheDocument();
  });

  it("lets an admin share a schema with one person and stop it again", async () => {
    const calls = show(true, [row("gld_hr")]);
    const box = await screen.findByTestId("shared-gld_hr");
    expect(box).toHaveTextContent("Shared with nobody.");
    await waitFor(() => expect([...box.querySelectorAll<HTMLOptionElement>("datalist option")].map((o) => o.value)).toEqual(["ann", "vic"]));
    await userEvent.type(screen.getByTestId("share-name-gld_hr"), "ann");
    await userEvent.click(screen.getByTestId("share-gld_hr"));
    await userEvent.click(await screen.findByRole("button", { name: "Stop sharing gld_hr with ann" }));
    await waitFor(() => expect(box).toHaveTextContent("Shared with nobody."));
    expect(calls.map(([method, url]) => [method, url.split("/catalog")[1]])).toEqual([
      ["PUT", "/restricted-schemas/gld_hr/people/ann"],
      ["DELETE", "/restricted-schemas/gld_hr/people/ann"],
    ]);
  });

  it("lets an admin share a schema with a group and stop it again", async () => {
    const calls = show(true, [row("gld_hr")]);
    await userEvent.selectOptions(await screen.findByTestId("share-group-gld_hr"), "HR team (2 members)");
    await waitFor(() => expect(screen.getByTestId("shared-gld_hr")).toHaveTextContent("Shared withgroup HR team (2 members)"));
    expect(screen.queryByTestId("share-group-gld_hr")).toBeNull(); // no other group is left
    await userEvent.click(screen.getByRole("button", { name: "Stop sharing gld_hr with the group HR team" }));
    await waitFor(() => expect(screen.getByTestId("shared-gld_hr")).toHaveTextContent("Shared with nobody."));
    expect(calls.map(([method, url]) => [method, url.split("/catalog")[1]])).toEqual([
      ["PUT", "/restricted-schemas/gld_hr/groups/g1"],
      ["DELETE", "/restricted-schemas/gld_hr/groups/g1"],
    ]);
  });

  it("only shows the list to engineers", async () => {
    show(false, [row("gld_hr", true, ["ann"])]);
    expect(await screen.findByTestId("restricted-gld_hr")).toHaveTextContent("Salaries");
    expect(screen.getByTestId("shared-gld_hr")).toHaveTextContent("Shared withann");
    expect(screen.queryByTestId("share-gld_hr")).toBeNull();
    expect(screen.queryByTestId("restrict-submit")).toBeNull();
    expect(screen.queryByTestId("unrestrict-gld_hr")).toBeNull();
  });
});
