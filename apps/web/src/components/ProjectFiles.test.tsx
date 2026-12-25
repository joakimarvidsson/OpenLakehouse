import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ProjectFiles, readFolder } from "./ProjectFiles";

afterEach(() => vi.unstubAllGlobals());

function file(path: string, body: string): File {
  const f = new File([body], path.split("/").pop()!);
  Object.defineProperty(f, "webkitRelativePath", { value: path });
  Object.defineProperty(f, "text", { value: async () => body });
  return f;
}

const FOLDER = [
  file("repo/.git/config", "x"),
  file("repo/lake/openlakehouse.json", "{}"),
  file("repo/lake/models/a.sql", "SELECT 1"),
  file("repo/lake/notebooks/n.py", "x = 1"),
  file("repo/lake/README.md", "hi"),
  file("repo/other/models/b.sql", "SELECT 2"),
];

function show(canEdit = true) {
  const bodies: { dry_run: boolean; files: Record<string, string>; expected_state?: string }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      const body = JSON.parse(String(init?.body));
      bodies.push(body);
      const changes = [
        { kind: "model", name: "a", action: "update", changes: ["sql"] },
        { kind: "dashboard", name: "Old", action: "only_here", changes: [] },
        { kind: "model", name: "same", action: "unchanged", changes: [] },
      ];
      return new Response(JSON.stringify({ applied: !body.dry_run, state: "s1", changes, ignored: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient()}>
      <ProjectFiles project="lab" canEdit={canEdit} />
    </QueryClientProvider>,
  );
  return bodies;
}

describe("Project files", () => {
  it("reads only the files of the project, from the folder that has openlakehouse.json", async () => {
    expect(await readFolder(FOLDER)).toEqual({ "openlakehouse.json": "{}", "models/a.sql": "SELECT 1", "notebooks/n.py": "x = 1" });
    await expect(readFolder([file("repo/a.sql", "x")])).rejects.toThrow("no openlakehouse.json");
  });

  it("shows the changes before it makes them", async () => {
    const bodies = show();
    fireEvent.change(screen.getByTestId("project-import"), { target: { files: FOLDER } });
    const dialog = await screen.findByTestId("project-import-dialog");
    expect(dialog).toHaveTextContent("Changed: model a (sql)");
    expect(dialog).toHaveTextContent("Not in the folder, left alone: dashboard Old");
    expect(dialog).not.toHaveTextContent("same");
    expect(bodies).toHaveLength(1);
    expect(bodies[0]!.dry_run).toBe(true);
    await userEvent.click(screen.getByTestId("project-import-apply"));
    expect(await screen.findByRole("status")).toHaveTextContent("Imported");
    expect(bodies[1]).toMatchObject({ dry_run: false, expected_state: "s1", files: { "models/a.sql": "SELECT 1" } });
    await waitFor(() => expect(screen.queryByTestId("project-import-dialog")).toBeNull());
  });

  it("offers analysts only the export", () => {
    show(false);
    expect(screen.getByTestId("project-export")).toBeEnabled();
    expect(screen.queryByTestId("project-import")).toBeNull();
  });
});
