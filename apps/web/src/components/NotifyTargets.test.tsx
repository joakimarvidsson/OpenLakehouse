import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { NotifyTarget } from "../api/types";
import { NotifyTargets } from "./NotifyTargets";

afterEach(() => vi.unstubAllGlobals());

function show(error: string | null = null) {
  let rows: NotifyTarget[] = [];
  const calls: [string, string, Record<string, unknown> | null][] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = init?.body ? JSON.parse(String(init.body)) : null;
      if (method !== "GET") calls.push([method, url.replace(/^.*\/api/, ""), body]);
      const json = (x: unknown) => new Response(JSON.stringify(x), { status: 200, headers: { "Content-Type": "application/json" } });
      if (url.endsWith("/test")) {
        rows = rows.map((r) => ({ ...r, last_error: error, last_sent_at: error ? null : "2026-12-27T10:00:00Z" }));
        return json({ ok: !error, error });
      }
      if (method === "POST") {
        rows = [{ id: "t1", name: body.name, kind: body.kind, shown: "example.org", events: body.events, enabled: true, last_sent_at: null, last_error: null, created_by: "root", created_at: "2026-12-27T10:00:00Z" }];
        return json(rows[0]);
      }
      if (method === "DELETE") {
        rows = [];
        return new Response(null, { status: 204 });
      }
      return json(rows);
    }),
  );
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <NotifyTargets />
    </QueryClientProvider>,
  );
  return calls;
}

describe("Destinations outside the platform", () => {
  it("adds a channel, sends a test at once and forgets the address", async () => {
    const calls = show();
    expect(await screen.findByText("Nobody is told yet")).toBeInTheDocument();
    await userEvent.type(screen.getByTestId("notify-name"), "Data team");
    await userEvent.type(screen.getByTestId("notify-url"), "https://example.org/secret-path");
    await userEvent.click(screen.getByLabelText("Alerts on metrics"));
    await userEvent.click(screen.getByTestId("notify-create"));
    await waitFor(() => expect(screen.getByTestId("notify-target")).toHaveTextContent("Last message"));
    expect(calls).toEqual([
      ["POST", "/notify-targets", { name: "Data team", kind: "slack", events: ["run_failed"], url: "https://example.org/secret-path" }],
      ["POST", "/notify-targets/t1/test", null],
    ]);
    expect(screen.getByTestId("notify-url")).toHaveValue("");
    await userEvent.click(screen.getByLabelText("Delete Data team"));
    expect(await screen.findByText("Nobody is told yet")).toBeInTheDocument();
  });

  it("says why a message did not arrive, and sends mail encrypted from the start on port 465", async () => {
    const calls = show("its mail server could not be reached");
    await userEvent.selectOptions(screen.getByTestId("notify-kind"), "email");
    for (const [id, text] of Object.entries({ name: "Me", host: "smtp.example.org", username: "lake", sender: "lake@example.org", to: "a@example.org, b@example.org", secret: "pw" })) // pragma: allowlist secret
      await userEvent.type(screen.getByTestId(`notify-${id}`), text);
    await userEvent.clear(screen.getByTestId("notify-port"));
    await userEvent.type(screen.getByTestId("notify-port"), "465");
    await userEvent.click(screen.getByTestId("notify-create"));
    expect(await screen.findByText(/did not arrive: its mail server could not be reached/)).toBeInTheDocument();
    expect(calls[0]![2]).toEqual({
      name: "Me",
      kind: "email",
      events: ["run_failed", "alert"],
      secret: "pw", // pragma: allowlist secret
      email: { host: "smtp.example.org", port: 465, security: "tls", username: "lake", sender: "lake@example.org", to: ["a@example.org", "b@example.org"] },
    });
  });
});
