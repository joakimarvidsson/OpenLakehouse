import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AgentTask } from "../api/types";
import { ScheduledQuestions, toCron } from "./ScheduledQuestions";

const TASK: AgentTask = {
  id: "t1",
  question: "Any failing checks?",
  cron: "30 7 * * 1-5",
  timezone: "Europe/Stockholm",
  enabled: true,
  next_run_at: "2026-12-23T06:30:00Z",
  last_run_at: "2026-12-22T06:31:00Z",
  last_error: null,
  conversation_id: "c1",
};

function show(tasks: AgentTask[], places: string[] = []) {
  const sent: [string, string, unknown][] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method && init.method !== "GET") {
        sent.push([init.method, url, init.body ? JSON.parse(String(init.body)) : null]);
        if (init.method === "DELETE") return new Response(null, { status: 204 });
      }
      if (url.endsWith("/for-answers")) return new Response(JSON.stringify(places), { headers: { "Content-Type": "application/json" } });
      return new Response(JSON.stringify(url.endsWith("/tasks") && !init?.body ? tasks : TASK), {
        headers: { "Content-Type": "application/json" },
      });
    }),
  );
  const onOpen = vi.fn();
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <ScheduledQuestions onOpen={onOpen} disabled={false} />
    </QueryClientProvider>,
  );
  return { sent, onOpen };
}

afterEach(() => vi.unstubAllGlobals());

describe("ScheduledQuestions", () => {
  it("turns a time and a rhythm into a cron expression", () => {
    expect(toCron("07:05", "day")).toBe("5 7 * * *");
    expect(toCron("18:00", "weekdays")).toBe("0 18 * * 1-5");
    expect(toCron("00:30", "week")).toBe("30 0 * * 1");
  });

  it("schedules a question in the browser's time zone", async () => {
    const { sent } = show([]);
    const user = userEvent.setup();
    await user.click(await screen.findByText("Ask on a schedule"));
    expect(screen.getByTestId("agent-task-create")).toBeDisabled();
    await user.type(screen.getByTestId("agent-task-question"), "Any failing checks?");
    await user.selectOptions(screen.getByTestId("agent-task-every"), "weekdays");
    await user.click(screen.getByTestId("agent-task-create"));
    await waitFor(() => expect(sent).toHaveLength(1));
    const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    expect(sent[0]).toEqual(["POST", "/api/assistant/tasks", { question: "Any failing checks?", cron: "0 7 * * 1-5", timezone }]);
  });

  it("lists questions, opens their answers, and pauses and deletes them", async () => {
    const { sent, onOpen } = show([TASK, { ...TASK, id: "t2", enabled: false, next_run_at: null, last_error: "no model", conversation_id: null }]);
    const user = userEvent.setup();
    await user.click(await screen.findByText("Scheduled questions (2)"));
    const [first, second] = screen.getAllByTestId("agent-task");
    expect(first).toHaveTextContent("Monday to Friday at 07:30 (Europe/Stockholm)");
    expect(second).toHaveTextContent("paused");
    expect(second).toHaveTextContent("The last time failed: no model");
    await user.click(screen.getByTestId("agent-task-open"));
    expect(onOpen).toHaveBeenCalledWith("c1");
    await user.click(screen.getByRole("button", { name: "Pause" }));
    await user.click(screen.getAllByRole("button", { name: /Delete scheduled question/ })[1]!);
    await waitFor(() => expect(sent).toHaveLength(2));
    expect(sent).toEqual([
      ["PATCH", "/api/assistant/tasks/t1", { enabled: false }],
      ["DELETE", "/api/assistant/tasks/t2", null],
    ]);
  });

  it("tells a place outside when the owner ticks that", async () => {
    const { sent } = show([TASK], ["Team chat"]);
    const user = userEvent.setup();
    await user.click(await screen.findByText("Scheduled questions (1)"));
    await user.click(await screen.findByRole("checkbox", { name: "Also tell Team chat" }));
    await waitFor(() => expect(sent).toEqual([["PATCH", "/api/assistant/tasks/t1", { tell: true }]]));
  });
});
