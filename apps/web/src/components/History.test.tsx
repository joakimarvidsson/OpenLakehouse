import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import type { AssetVersion } from "../api/types";
import { Deleted, History } from "./History";

const wrap = (children: ReactNode) =>
  render(<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{children}</QueryClientProvider>);

const version = (id: string, sql: string, changes: string[]): AssetVersion => ({
  id,
  action: "update",
  changed_by: "maria",
  changed_at: "2026-12-20T10:00:00Z",
  changes,
  written_by: "omar",
  written_at: "2026-12-01T10:00:00Z",
  content: { sql },
});

describe("History", () => {
  it("shows each change with its SQL diff and goes back to before it", async () => {
    const restore = vi.fn(async (_: string) => ({}));
    const onRestored = vi.fn();
    const load = async () => [version("v2", "SELECT 2", ["sql"]), version("v1", "SELECT 2", ["description"])];
    wrap(<History queryKey={["h"]} load={load} restore={restore} onRestored={onRestored} code="SELECT 3" note="n" />);
    const [latest, first] = await screen.findAllByTestId("history-version");
    expect(latest).toHaveTextContent("maria changed sql");
    expect(within(latest!).getByTestId("history-diff")).toHaveTextContent("- SELECT 2+ SELECT 3");
    expect(within(first!).queryByTestId("history-diff")).toBeNull(); // only the description changed
    await userEvent.click(within(first!).getByTestId("history-restore"));
    await waitFor(() => expect(onRestored).toHaveBeenCalled());
    expect(restore.mock.calls[0]![0]).toBe("v1");
  });

  it("says why going back is not possible", async () => {
    const restore = async () => {
      throw new Error("Model x refers to an unknown model");
    };
    wrap(<History queryKey={["h"]} load={async () => [version("v1", "a", ["sql"])]} restore={restore} onRestored={vi.fn()} note="n" />);
    await userEvent.click(await screen.findByTestId("history-restore"));
    expect(await screen.findByTestId("history-error")).toHaveTextContent("unknown model");
  });

  it("says that nothing changed yet", async () => {
    wrap(<History queryKey={["h"]} load={async () => []} restore={vi.fn()} onRestored={vi.fn()} note="n" />);
    expect(await screen.findByText(/No changes since it was created/)).toBeInTheDocument();
  });
});

describe("Deleted", () => {
  it("restores a deleted item and shows nothing without one", async () => {
    const item = { id: "d1", name: "Sales", version_id: "v9", deleted_by: "ana", deleted_at: "2026-12-20T10:00:00Z" };
    const restore = vi.fn(async (_: unknown) => ({}));
    const onRestored = vi.fn();
    const { unmount } = wrap(<Deleted queryKey={["d"]} load={async () => [item]} restore={restore} onRestored={onRestored} />);
    await userEvent.click(await screen.findByRole("button", { name: "Restore Sales" }));
    await waitFor(() => expect(onRestored).toHaveBeenCalledWith(item));
    unmount();
    const load = vi.fn(async () => []);
    const { container } = wrap(<Deleted queryKey={["d"]} load={load} restore={restore} onRestored={onRestored} />);
    await waitFor(() => expect(load).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
