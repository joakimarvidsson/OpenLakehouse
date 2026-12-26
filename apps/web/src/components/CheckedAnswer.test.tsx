import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, expect, it, vi } from "vitest";
import type { AgentTurn, SavedQuery } from "../api/types";
import { CheckedAnswer, SavedQuestion } from "./CheckedAnswer";

afterEach(() => vi.unstubAllGlobals());

const SQL = "SELECT count(*) FROM t";
const QUESTION = "How many active customers?";
const turn = (over: Partial<AgentTurn> = {}): AgentTurn => ({
  answer: "2",
  steps: [
    { tool: "run_sql", arguments: { sql: "SELECT 1" }, ok: true },
    { tool: "run_sql", arguments: { sql: SQL }, ok: true },
    { tool: "run_sql", arguments: { sql: "SELECT nope" }, ok: false },
  ],
  proposals: [],
  model: null,
  provider: null,
  executes: false,
  ...over,
});
const saved: SavedQuery = { id: "s1", name: "Active", sql: SQL, description: "", created_by: "ann", created_at: "2026-12-01" };

function show(ui: ReactNode, fail = false) {
  const calls: [string, string, unknown][] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init: RequestInit = {}) => {
      calls.push([init.method ?? "GET", url, init.body ? JSON.parse(String(init.body)) : null]);
      if (init.method === "DELETE" && !url.endsWith("/question")) return new Response(null, { status: 204 });
      if (fail && init.method === "PUT") return new Response(JSON.stringify({ detail: "It reads a restricted schema" }), { status: 422 });
      return new Response(JSON.stringify({ ...saved, question: init.method === "PUT" ? QUESTION : null }), { status: 200 });
    }),
  );
  render(<QueryClientProvider client={new QueryClient()}>{ui}</QueryClientProvider>);
  return calls;
}

it("says that an answer came from a checked query", () => {
  show(<CheckedAnswer turn={turn({ checked: [{ id: "s1", name: "Active", question: QUESTION, checked_by: "eva" }] })} question="?" canCheck />);
  expect(screen.getByTestId("agent-checked")).toHaveTextContent(`Answered with a query that eva checked for “${QUESTION}”.`);
  expect(screen.queryByTestId("agent-keep")).not.toBeInTheDocument();
});

it("keeps the last query that worked for the question", async () => {
  const calls = show(<CheckedAnswer turn={turn()} question={QUESTION} canCheck />);
  const user = userEvent.setup();
  await user.click(screen.getByTestId("agent-keep"));
  expect(screen.getByText(SQL)).toBeInTheDocument();
  await user.click(screen.getByTestId("checked-save"));
  expect(await screen.findByTestId("agent-kept")).toHaveTextContent(QUESTION);
  expect(calls).toEqual([
    ["POST", "/api/sql/saved", { name: QUESTION, sql: SQL }],
    ["PUT", "/api/sql/saved/s1/question", { question: QUESTION }],
  ]);
});

it("leaves nothing behind when the query is refused", async () => {
  const calls = show(<CheckedAnswer turn={turn()} question={QUESTION} canCheck />, true);
  const user = userEvent.setup();
  await user.click(screen.getByTestId("agent-keep"));
  await user.click(screen.getByTestId("checked-save"));
  expect(await screen.findByRole("alert")).toHaveTextContent("It reads a restricted schema");
  expect(calls.at(-1)?.slice(0, 2)).toEqual(["DELETE", "/api/sql/saved/s1"]);
});

it("offers it to engineers only, and only when a query was run", () => {
  show(
    <>
      <CheckedAnswer turn={turn()} question={QUESTION} canCheck={false} />
      <CheckedAnswer turn={turn({ steps: [] })} question={QUESTION} canCheck />
      <SavedQuestion s={saved} canCheck={false} />
    </>,
  );
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

it("sets, shows and removes the question of a saved query", async () => {
  const calls = show(
    <>
      <SavedQuestion s={saved} canCheck />
      <SavedQuestion s={{ ...saved, id: "s2", question: QUESTION, checked_by: "eva" }} canCheck problem="No column amount" />
    </>,
  );
  const user = userEvent.setup();
  expect(screen.getAllByTestId("saved-question")[1]).toHaveTextContent(`Answers “${QUESTION}” · checked by eva`);
  expect(screen.getByTestId("saved-problem")).toHaveTextContent("cannot use it: No column amount");
  await user.click(screen.getAllByTestId("saved-check")[0]!);
  expect(screen.getByTestId("checked-save")).toBeDisabled();
  await user.type(screen.getByTestId("checked-question"), `${QUESTION}{Enter}`);
  await waitFor(() => expect(calls).toContainEqual(["PUT", "/api/sql/saved/s1/question", { question: QUESTION }]));
  await user.click(screen.getByTestId("saved-uncheck"));
  await waitFor(() => expect(calls).toContainEqual(["DELETE", "/api/sql/saved/s2/question", null]));
});
