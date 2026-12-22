import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ScheduledAnswers } from "./ScheduledAnswers";

const TASK = {
  id: "t1",
  question: "Any failing checks?",
  cron: "0 7 * * *",
  timezone: "UTC",
  enabled: true,
  next_run_at: null,
  last_run_at: "2026-12-21T07:01:00Z",
  last_error: null,
  conversation_id: "c1",
  last_answer: "One: country is missing.",
};

function show(tasks: unknown[]) {
  const fetch = vi.fn(async () => new Response(JSON.stringify(tasks), { headers: { "Content-Type": "application/json" } }));
  vi.stubGlobal("fetch", fetch);
  const { container } = render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter>
        <ScheduledAnswers />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { fetch, container };
}

afterEach(() => vi.unstubAllGlobals());

describe("ScheduledAnswers", () => {
  it("shows the newest answers first, a failure instead of an old answer, and links to the conversation", async () => {
    show([
      TASK,
      { ...TASK, id: "t2", question: "Failed runs?", last_run_at: "2026-12-22T07:01:00Z", last_error: "no model" },
      { ...TASK, id: "t3", question: "Not asked yet", last_run_at: null },
    ]);
    const items = await screen.findAllByTestId("home-answer");
    expect(items).toHaveLength(2);
    expect(items[0]).toHaveTextContent("Failed runs?The last time failed: no model");
    expect(items[0]).not.toHaveTextContent("country");
    expect(items[1]).toHaveTextContent("Any failing checks?One: country is missing.");
    expect(screen.getAllByRole("link", { name: "Read the answers" })[1]).toHaveAttribute("href", "/assistant?conversation=c1");
  });

  it("stays away when nothing was asked on a schedule", async () => {
    const { fetch, container } = show([]);
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });
});
